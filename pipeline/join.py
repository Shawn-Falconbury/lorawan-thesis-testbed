"""The sparse-to-dense join, guarded.

One named function, per DEC-029. Not inlined at each call site, because the failure mode
here is silent and the guard must be impossible to skip.

THE FAILURE MODE
----------------
`network_stats` tags `device_eui`; every collector measurement (`adr_control`,
`adr_uplink`, `adr_downlink`) tags `dev_eui`. An inner join on mismatched keys returns
ZERO ROWS -- and under standing rule 4 zero rows is indistinguishable from a converged
fleet emitting nothing. Every window would come out `benign-silent`, the dataset would
look entirely plausible, and nothing would flag it.

That is the fourth appearance of absence-as-no-information in this project (DEC-006,
DEC-026, DEC-031, and here), which is why this join asserts instead of returning empty.

WHY dev_eui WON
---------------
Realigning only the two new measurements would split the collector internally against
`adr_control`'s history. Realigning all three means rewriting the tag on 13 days of
irreplaceable `adr_control` points -- InfluxDB 2.x cannot rename a tag in place -- for
cosmetic gain. One rename at join time is reversible and touches no history.
"""
from collections import Counter

from exclusions import ZERO_EUI

DENSE_KEY = "device_eui"     # network_stats
CANON_KEY = "dev_eui"        # adr_control, adr_uplink, adr_downlink


class JoinGuardError(AssertionError):
    pass


def normalise_device_key(dense_rows, sparse_rows, strict=True):
    """Rename the dense stream's key to the canonical one, filter, then assert.

    `dense_rows` and `sparse_rows` are iterables of dicts. Returns
    (dense, sparse, report). The order of operations matters:

      1. rename  device_eui -> dev_eui
      2. FILTER  the zero EUI  (DEC-031)  -- must precede step 3
      3. assert  non-empty, and per-device row-count agreement

    Step 2 before step 3 is not cosmetic. The zero-EUI rows exist in `adr_uplink` and
    never in `network_stats`, so leaving them in trips the count assertion correctly but
    spuriously, on every build. An assertion that cries wolf is one you learn to ignore --
    the same lesson the secrets gate learned when it matched variable names instead of
    secret values.
    """
    report = {"renamed": 0, "zero_eui_dropped_dense": 0, "zero_eui_dropped_sparse": 0}

    dense = []
    for r in dense_rows:
        r = dict(r)
        if DENSE_KEY in r:
            r[CANON_KEY] = r.pop(DENSE_KEY)
            report["renamed"] += 1
        dense.append(r)

    def _drop_zero(rows, tag):
        kept = []
        for r in rows:
            if r.get(CANON_KEY) == ZERO_EUI:
                report[tag] += 1        # counted, never silent
                continue
            kept.append(r)
        return kept

    dense = _drop_zero(dense, "zero_eui_dropped_dense")
    sparse = _drop_zero([dict(r) for r in sparse_rows], "zero_eui_dropped_sparse")

    if strict:
        _assert_non_empty(dense, sparse)
    report["count_agreement"] = _assert_count_agreement(dense, sparse, strict)
    report["devices"] = sorted({r[CANON_KEY] for r in dense if CANON_KEY in r})
    return dense, sparse, report


def _assert_non_empty(dense, sparse):
    if not dense:
        raise JoinGuardError(
            "Dense stream is EMPTY after the key rename. This is the DEC-029 failure: an "
            "empty result is indistinguishable from a converged fleet emitting nothing. "
            "Check that network_stats is being read and still tags '%s'." % DENSE_KEY)
    if not sparse:
        raise JoinGuardError(
            "Sparse stream is EMPTY. Legitimate ONLY on a converged ADR-disabled network "
            "(DEC-006) -- pass strict=False and say so explicitly rather than letting an "
            "empty result pass as a finding.")


def _assert_count_agreement(dense, sparse, strict):
    """adr_uplink and network_stats are written by different processes from the same
    frames, so they must agree per device, frame for frame.

    Measured 2026-08-29 over 50 minutes: exact agreement on all 8 delivering devices
    (93/93, 20/20, 100/100, 93/93, 100/100, 92/92, 10/10, 93/93). That makes this a cheap
    and strong invariant rather than a hopeful one. Divergence means one path dropped
    frames, and should stop the build.
    """
    d = Counter(r[CANON_KEY] for r in dense if CANON_KEY in r)
    s = Counter(r[CANON_KEY] for r in sparse
                if r.get("_measurement") == "adr_uplink" and CANON_KEY in r)
    if not s:
        return {"checked": False, "reason": "no adr_uplink rows in the sparse set"}
    bad = {k: (d.get(k, 0), s[k]) for k in s if d.get(k, 0) != s[k]}
    if bad and strict:
        raise JoinGuardError(
            "Per-device row-count disagreement between adr_uplink and network_stats: %s "
            "(dense, sparse). These are written by different processes from the same "
            "frames and agreed exactly on all 8 devices when measured. Divergence means "
            "one path dropped frames -- investigate before building." % bad)
    return {"checked": True, "disagreements": bad}
