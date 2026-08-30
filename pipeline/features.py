#!/usr/bin/env python3
"""Device-time-window builder: exclusions, labels, session features.

Run `python3 features.py --selftest` to exercise every guard without touching InfluxDB.

The unit of observation is the DEVICE-TIME-WINDOW (DEC-006), not the frame. Window length
is NOT fixed here -- that is gate G2's output, and episode length is then derived from it
as an exact multiple (DEC-017), with an arm of >= ~40 min so it contains an ADRACKReq
event (DEC-027).
"""
import argparse
import datetime as dt
import sys

from exclusions import (EXCLUSIONS, ZERO_EUI, RAK4631_NODE2, STM32_NODE2, STM32_NODE1,
                        KIND_GAP, assert_inexact_are_subsumed, subsumed_by_e003, _at,
                        UTC, CDT)
from join import normalise_device_key, JoinGuardError


# ---------------------------------------------------------------- exclusions
def apply_exclusions(rows, ts_key="_time", eui_key="dev_eui"):
    """Drop excluded rows. Returns (kept, report) with a per-exclusion hit count.

    Counted, never silent. A filter that drops rows without saying how many is the same
    failure as an absence that carries no information.
    """
    assert_inexact_are_subsumed()
    report = {e.eid: 0 for e in EXCLUSIONS}
    report["_kept"] = 0
    report["_dropped"] = 0          # rows, not hits: a row may match several entries
    report["_zero_eui"] = 0
    kept = []
    for r in rows:
        eui, ts = r.get(eui_key), r.get(ts_key)
        if eui == ZERO_EUI:
            report["_zero_eui"] += 1
            continue
        # Count EVERY matching exclusion, not just the first. Overlaps are common and
        # they do not mean the same thing: E-002 is a GAP (nothing was observed) while
        # E-003 is a CUTOVER (real data, incomparable config). Attributing a row to
        # whichever entry happens to come first in the list makes the audit column say
        # something arbitrary about WHY data is missing -- and rule 4 exists precisely
        # because those two reasons must never be confused.
        hits = [e.eid for e in EXCLUSIONS if e.covers(eui, ts)]
        if hits:
            for eid in hits:
                report[eid] += 1
            report["_dropped"] += 1
            continue
        kept.append(r)
    report["_kept"] = len(kept)
    return kept, report


def apply_e006(window_rows, flag_key="defy"):
    """E-006, standing: a window whose measured g_adr_defy flag is NOT CONSTANT belongs
    to neither class and is excluded from BOTH training and evaluation (DEC-017).

    g_adr_defy is volatile (DEC-010), so the flag can flip mid-window. Returns
    (is_clean, distinct_values).
    """
    vals = {r.get(flag_key) for r in window_rows if r.get(flag_key) is not None}
    return (len(vals) <= 1), vals


# ---------------------------------------------------------------- labels
ATTACK_CAPABLE = {STM32_NODE2}


def defy_flag(dev_eui, measured):
    """Resolve the attack flag for a device.

    RAK4631-Node2 HAS NO g_adr_defy -- it runs stock firmware and is benign BY
    CONSTRUCTION, not by readback (DEC-020). Returning None there would let a null
    propagate as a missing value and, downstream, as an imputed or dropped row. It is not
    missing; it is known to be 0. Encode the knowledge, not the absence.

    Any other device that is not attack-capable is benign for the same structural reason.
    Only the attack node's flag comes from measurement (DEC-010) -- never from intent.
    """
    if dev_eui in ATTACK_CAPABLE:
        if measured is None:
            raise ValueError(
                "No measured g_adr_defy for the attack node %s. Ground truth is what the "
                "modem REPORTS (DEC-010); intended state is not a substitute." % dev_eui)
        return int(measured)
    return 0


def stratum(defy, has_session_start, downlink_elicited):
    """The 2x3 label (DEC-017, extended DEC-025, REDEFINED DEC-027).

    The second axis used to mean 'a MAC command is present'. Since DEC-027 it means
    'a downlink was elicited by ADRACKReq, whatever its shape'. That redefinition
    REPOPULATES attack-keepalive -- which DEC-026 found empty under the old reading --
    and SHRINKS attack-quiescent, whose recall DEC-026 names the headline honesty
    problem. The figure therefore changes meaning and must be reported against this
    definition, not the old one.
    """
    side = "attack" if defy else "benign"
    if has_session_start:
        return side + ("-active" if defy else "-converging")
    if downlink_elicited:
        return side + "-keepalive"
    return side + ("-quiescent" if defy else "-silent")


# ---------------------------------------------------------------- session features
def session_features(window_rows, window_start, ts_key="_time", devaddr_key="devaddr"):
    """session_id, secs_since_session_start, session_start_in_window (DEC-017).

    A session begins at OTAA join, which is visible as a DevAddr change.

    G2 must test session_start_in_window for COLLINEARITY with adr_exchange_present. A
    session start almost always produces an ADR burst, so the two may be near-duplicates;
    if they are, keeping both inflates apparent feature count without adding information.
    """
    if not window_rows:
        return {"session_id": None, "secs_since_session_start": None,
                "session_start_in_window": 0}
    rows = sorted(window_rows, key=lambda r: r[ts_key])
    addrs = [r.get(devaddr_key) for r in rows if r.get(devaddr_key)]
    session_id = addrs[-1] if addrs else None
    changed = len({a for a in addrs}) > 1
    first = rows[0][ts_key]
    return {
        "session_id": session_id,
        "secs_since_session_start": (rows[-1][ts_key] - first).total_seconds(),
        "session_start_in_window": 1 if changed else 0,
    }


# ---------------------------------------------------------------- downlink shape
def downlink_shape_features(dl_rows, answered_adr_ack_req):
    """The DEC-027 sustained-regime discriminant, WITH BOTH GUARDS.

    Unguarded this feature is worse than useless. T1000A-Node1 still sends
    ConfirmedDataUp (a live, never-fixed DEC-005 violation), so ChirpStack returns a bare
    12-byte ACK downlink that is identical to the Mechanism B keepalive answer on
    fopts_len, mac_count AND phy_len -- differing only in FCtrl bit 5. Measured on air:

        Mechanism B   len=12 fopts_len=0 mac_count=0 ack=0
        T1000A ACK    len=12 fopts_len=0 mac_count=0 ack=1

    Guard 1: ack == 0.  Guard 2: the answered uplink carried adr_ack_req == 1.
    Without both, every confirmed uplink on the fleet scores as Mechanism B.

    Note linkadr_count, NOT mac_count: mac_count==2 occurs for two different reasons --
    at session start it is LinkADR plus another command (fopts_len=7, linkadr_count=1),
    at a benign keepalive it is TWO LinkADRReq (fopts_len=10, linkadr_count=2).
    """
    if not answered_adr_ack_req:
        return {"dl_present": 0, "dl_bare_at_adrackreq": None}   # not applicable
    valid = [d for d in dl_rows if int(d.get("ack", 0)) == 0]
    if not valid:
        return {"dl_present": 0, "dl_bare_at_adrackreq": None}
    d = valid[-1]
    return {
        "dl_present": 1,
        "dl_fopts_len": int(d.get("fopts_len", 0)),
        "dl_mac_count": int(d.get("mac_count", 0)),
        "dl_linkadr_count": int(d.get("linkadr_count", 0)),
        "dl_ack": 0,
        "dl_bare_at_adrackreq": 1 if int(d.get("mac_count", 0)) == 0 else 0,
    }


# ---------------------------------------------------------------- selftest
def selftest():
    fails = []

    def chk(name, got, exp):
        ok = got == exp
        print("  %-46s %-22s %s" % (name, repr(got), "ok" if ok else "EXPECTED %r" % (exp,)))
        if not ok:
            fails.append(name)

    print("exclusions")
    floor = assert_inexact_are_subsumed()
    chk("E-003 floor subsumes inexact entries", bool(floor), True)
    chk("entries subsumed by E-003", sorted(subsumed_by_e003()),
        ["C-001", "E-001", "E-002", "E-004", "E-005"])
    rows = [
        {"dev_eui": STM32_NODE2, "_time": _at(2026, 8, 30, 1, 0, 0, UTC)},   # E-011
        {"dev_eui": STM32_NODE2, "_time": _at(2026, 8, 29, 18, 0, 0, UTC)},  # E-010
        {"dev_eui": STM32_NODE1, "_time": _at(2026, 8, 20, 12, 0, 0, UTC)},  # E-003
        {"dev_eui": ZERO_EUI,    "_time": _at(2026, 8, 30, 3, 0, 0, UTC)},   # DEC-031
        {"dev_eui": RAK4631_NODE2, "_time": _at(2026, 8, 29, 10, 43, 0, CDT)},  # E-008 widened
        {"dev_eui": STM32_NODE1, "_time": _at(2026, 8, 30, 3, 0, 0, UTC)},   # clean
    ]
    kept, rep = apply_exclusions(rows)
    chk("kept rows", len(kept), 1)
    chk("E-011 hits", rep["E-011"], 1)
    chk("E-010 hits", rep["E-010"], 1)
    chk("E-003 hits", rep["E-003"], 1)
    chk("E-002 ALSO hits the same row (overlap)", rep["E-002"], 1)
    chk("rows dropped (not hits)", rep["_dropped"], 4)
    chk("E-008 hits the 10:43 burst (widened)", rep["E-008"], 1)
    chk("zero-EUI counted not silent", rep["_zero_eui"], 1)

    print("E-006 standing rule")
    chk("constant flag is clean", apply_e006([{"defy": 1}, {"defy": 1}])[0], True)
    chk("flipped flag is EXCLUDED", apply_e006([{"defy": 1}, {"defy": 0}])[0], False)

    print("labels")
    chk("RAK4631-Node2 benign by construction, not null", defy_flag(RAK4631_NODE2, None), 0)
    chk("attack node uses MEASURED flag", defy_flag(STM32_NODE2, "1"), 1)
    try:
        defy_flag(STM32_NODE2, None)
        chk("attack node with no measurement raises", False, True)
    except ValueError:
        chk("attack node with no measurement raises", True, True)
    chk("attack + session start", stratum(1, True, False), "attack-active")
    chk("benign + session start", stratum(0, True, False), "benign-converging")
    chk("attack + elicited downlink (DEC-027)", stratum(1, False, True), "attack-keepalive")
    chk("benign + elicited downlink", stratum(0, False, True), "benign-keepalive")
    chk("attack + nothing", stratum(1, False, False), "attack-quiescent")
    chk("benign + nothing", stratum(0, False, False), "benign-silent")

    print("join guard")
    dense = [{"device_eui": STM32_NODE1, "_time": 1}, {"device_eui": ZERO_EUI, "_time": 2}]
    sparse = [{"dev_eui": STM32_NODE1, "_measurement": "adr_uplink"},
              {"dev_eui": ZERO_EUI, "_measurement": "adr_uplink"}]
    d, s, rep = normalise_device_key(dense, sparse)
    chk("renamed device_eui -> dev_eui", rep["renamed"], 2)
    chk("zero-EUI dropped from dense", rep["zero_eui_dropped_dense"], 1)
    chk("zero-EUI dropped from sparse", rep["zero_eui_dropped_sparse"], 1)
    chk("counts agree after filtering", rep["count_agreement"]["disagreements"], {})
    try:
        normalise_device_key([], sparse)
        chk("empty dense raises (DEC-029)", False, True)
    except JoinGuardError:
        chk("empty dense raises (DEC-029)", True, True)
    try:
        normalise_device_key([{"device_eui": STM32_NODE1}],
                             [{"dev_eui": STM32_NODE1, "_measurement": "adr_uplink"},
                              {"dev_eui": STM32_NODE1, "_measurement": "adr_uplink"}])
        chk("count disagreement raises", False, True)
    except JoinGuardError:
        chk("count disagreement raises", True, True)

    print("downlink shape guards (DEC-028 confounder)")
    mech_b = [{"ack": 0, "fopts_len": 0, "mac_count": 0, "linkadr_count": 0}]
    honest = [{"ack": 0, "fopts_len": 10, "mac_count": 2, "linkadr_count": 2}]
    t1000a = [{"ack": 1, "fopts_len": 0, "mac_count": 0, "linkadr_count": 0}]
    chk("Mechanism B answer is bare", downlink_shape_features(mech_b, True)["dl_bare_at_adrackreq"], 1)
    chk("honest answer is not bare", downlink_shape_features(honest, True)["dl_bare_at_adrackreq"], 0)
    chk("T1000A ACK EXCLUDED by ack guard", downlink_shape_features(t1000a, True)["dl_present"], 0)
    chk("no ADRACKReq -> not applicable", downlink_shape_features(mech_b, False)["dl_present"], 0)

    print("session features")
    t0 = _at(2026, 8, 30, 1, 0, 0, UTC)
    sf = session_features([{"_time": t0, "devaddr": "AAAA"},
                           {"_time": t0 + dt.timedelta(seconds=60), "devaddr": "BBBB"}], t0)
    chk("session start detected via DevAddr change", sf["session_start_in_window"], 1)
    chk("secs_since_session_start", sf["secs_since_session_start"], 60.0)

    print("\nSELFTEST %s" % ("FAILED: %s" % fails if fails else "PASS"))
    return 1 if fails else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        sys.exit(selftest())
    ap.print_help()
