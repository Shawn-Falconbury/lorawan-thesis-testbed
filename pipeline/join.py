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

import datetime as _dt

from exclusions import ZERO_EUI, HELTEC_1, STM32_NODE2, LILYGO_2

DENSE_KEY = "device_eui"     # network_stats
CANON_KEY = "dev_eui"        # adr_control, adr_uplink, adr_downlink


class JoinGuardError(AssertionError):
    pass


# DEC-062. The writers record f_cnt at DIFFERENT WIDTHS: adr_uplink carries the 16-bit
# FHDR counter, network_stats ChirpStack's 32-bit reconstruction. After a wrap the same
# frame is 1965 in one and 67501 (= 65536 + 1965) in the other, at the same instant.
# Frame identity is therefore compared modulo 2^16.
FCNT_MOD = 65536


# KNOWN, ATTRIBUTED divergences between the two writers (DEC-060). Each entry is ONE
# frame, held by exactly one writer, with its cause. The guard requires the observed
# divergence to equal the entries in range EXACTLY: an unregistered difference fails,
# and so does a registered one that is no longer observed (a stale entry is a lie).
#   (device, writer_that_HAS_it, f_cnt, UTC reception time, reason)
KNOWN_DIVERGENCE = [
    (HELTEC_1, "adr_uplink", 14989, _dt.datetime(2026, 9, 5, 7, 7, 46, tzinfo=_dt.timezone.utc),
     "Run 004. Nightly restic started 02:07:43 CDT and stops chirpstack-influxdb-bridge "
     "(the network_stats writer) around the InfluxDB cold copy; this frame arrived 3.7 s "
     "later. f_cnt 14988 and 14990 are in both writers. The collector buffered it; the "
     "bridge did not. DEC-047 residue on one writer."),
    (STM32_NODE2, "adr_uplink", 67, _dt.datetime(2026, 10, 4, 7, 6, 35, 963341, tzinfo=_dt.timezone.utc),
     "Run 006 episode 18. Nightly restic started 02:06:31 CDT and stopped InfluxDB 02:06:33-34; "
     "this frame (the fPort-0 keepalive reply, DEC-072) arrived ~2 s later. f_cnt 66 and 68 "
     "are in both writers. The collector buffered it; the network_stats bridge did not. "
     "Same DEC-047 residue as the Run 004 entry above."),
    (LILYGO_2, "adr_uplink", 4939, _dt.datetime(2026, 10, 4, 7, 6, 36, 176328, tzinfo=_dt.timezone.utc),
     "Run 006 window, admitted fleet. Same restic InfluxDB stop as the Node2 entry above "
     "(02:06:33-34 CDT); this frame arrived ~2 s later, 0.2 s after that one. The collector "
     "buffered it; the network_stats bridge did not. DEC-047 residue on one writer."),
]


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
    frames, so they must hold THE SAME FRAMES per device.

    Measured 2026-08-29 over 50 minutes: exact agreement on all 8 delivering devices.
    DEC-060 tightened this from a per-device COUNT to a per-device multiset of f_cnt
    (multiset because the attack node restarts f_cnt every episode): two offsetting
    errors pass a count and fail this. The residual must equal KNOWN_DIVERGENCE in range.
    """
    dfc, sfc, span = {}, {}, {}
    for r in dense:
        if CANON_KEY in r and "frame_counter" in r:
            dfc.setdefault(r[CANON_KEY], Counter())[int(r["frame_counter"]) % FCNT_MOD] += 1
    for r in sparse:
        if r.get("_measurement") == "adr_uplink" and CANON_KEY in r:
            sfc.setdefault(r[CANON_KEY], Counter())[int(r["fcnt"]) % FCNT_MOD] += 1
            lo, hi = span.get(r[CANON_KEY], (r["_time"], r["_time"]))
            span[r[CANON_KEY]] = (min(lo, r["_time"]), max(hi, r["_time"]))
    if not sfc:
        return {"checked": False, "reason": "no adr_uplink rows in the sparse set"}

    observed, expected = set(), set()
    for dev in sfc:
        d, u = dfc.get(dev, Counter()), sfc[dev]
        for f, n in (u - d).items():
            observed.update((dev, "adr_uplink", f, i) for i in range(n))
        for f, n in (d - u).items():
            observed.update((dev, "network_stats", f, i) for i in range(n))
    for dev, writer, f, t, _why in KNOWN_DIVERGENCE:
        if dev in span and span[dev][0] <= t <= span[dev][1]:
            expected.add((dev, writer, f, 0))
    unexplained = sorted(observed - expected)
    stale = sorted(expected - observed)
    if (unexplained or stale) and strict:
        raise JoinGuardError(
            "adr_uplink and network_stats do not hold the same frames. Unexplained "
            "(device, writer-that-has-it, f_cnt, n): %s. Registered but NOT observed: %s. "
            "One path dropped frames -- investigate, attribute, and register in "
            "KNOWN_DIVERGENCE before building (DEC-060)." % (unexplained[:5], stale[:5]))
    return {"checked": True, "frames_compared": sum(sum(c.values()) for c in sfc.values()),
            "known_divergence_matched": len(expected & observed),
            "unexplained": unexplained, "stale": stale}
