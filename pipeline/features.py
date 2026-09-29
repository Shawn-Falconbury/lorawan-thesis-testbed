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
import math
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
    """session_id, diag_window_span_s, session_start_in_window (DEC-017, DEC-061).

    diag_window_span_s was secs_since_session_start until DEC-061. It is the span from the
    first uplink IN THE WINDOW to the last -- about the window length on every full
    window -- not time since the session began, which Feature Spec 2.1a defined it as.
    Renamed so the name says what it measures, and barred from every model.

    A session begins at OTAA join, which is visible as a DevAddr change.

    G2 must test session_start_in_window for COLLINEARITY with adr_exchange_present. A
    session start almost always produces an ADR burst, so the two may be near-duplicates;
    if they are, keeping both inflates apparent feature count without adding information.
    """
    if not window_rows:
        return {"session_id": None, "diag_window_span_s": None,
                "session_start_in_window": 0}
    rows = sorted(window_rows, key=lambda r: r[ts_key])
    addrs = [r.get(devaddr_key) for r in rows if r.get(devaddr_key)]
    session_id = addrs[-1] if addrs else None
    changed = len({a for a in addrs}) > 1
    first = rows[0][ts_key]
    return {
        "session_id": session_id,
        "diag_window_span_s": (rows[-1][ts_key] - first).total_seconds(),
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


# ---------------------------------------------------------------- uplink metadata (2.2)
class MetadataError(RuntimeError):
    pass


def lora_toa_ms(sf, bw_hz, phy_len, cr=1, preamble=8, explicit_header=True, crc=True):
    """LoRa time-on-air (Semtech AN1200.13). DE on when a symbol exceeds 16 ms."""
    tsym = (2 ** sf) / float(bw_hz) * 1000.0
    de = 1 if tsym > 16.0 else 0
    h = 0 if explicit_header else 1
    num = 8 * phy_len - 4 * sf + 28 + (16 if crc else 0) - 20 * h
    n_payload = 8 + max(int(math.ceil(num / (4.0 * (sf - 2 * de)))) * (cr + 4), 0)
    return (preamble + 4.25) * tsym + n_payload * tsym


def _mode(xs):
    return max(set(xs), key=xs.count) if xs else None


def uplink_metadata_features(ups, dense_rows):
    """Feature Specification 2.2, one device-time-window. Label-free by construction.

    TWO WRITERS, ONE CHECK. network_stats.spreading_factor and adr_uplink.sf come from
    different processes; matched on frame counter they must agree, and a disagreement is
    a real fault (Feature Spec 2.2), so it RAISES. freq_hz is not a feature: under the
    fixed sub-band-2 plan it is a function of channel. It is ASSERTED against the plan.

    DR COUPLING (DEC-058, measured on Run 005). sf, bw and time-on-air ARE the data rate
    and sit in DR_ABLATION. Inter-arrival spread, RSSI variance and uplinks_in_window
    carry it INDIRECTLY: an SF10->SF7 step shortens one reception-timestamped gap by the
    airtime difference, and ADR TX-power steps move RSSI. They cannot be ablated
    cleanly and are tagged in windows.DR_COUPLED_INDIRECT instead.
    """
    if not ups:
        return {}
    # network_stats carries the 32-bit counter, adr_uplink the 16-bit one (DEC-062): match
    # modulo 2^16, or after a wrap no frame matches and the SF check silently checks nothing.
    dense_by_fc = {}
    for d in dense_rows:
        dense_by_fc[int(d["frame_counter"]) % 65536] = d
    matched = 0
    for u in ups:
        if u.get("sf") is None:
            raise MetadataError("adr_uplink row without sf -- pre-DEC-040 data cannot "
                                "supply 2.2 and must not be windowed as if it could")
        d = dense_by_fc.get(int(u["fcnt"]) % 65536)
        matched += d is not None
        if d is not None and int(d["spreading_factor"]) != int(u["sf"]):
            raise MetadataError("sf disagreement at f_cnt %s: adr_uplink %s, network_stats %s"
                                % (u["fcnt"], u["sf"], d["spreading_factor"]))
        ch, fr = int(u["channel"]), int(u["freq_hz"])
        if not (0 <= ch <= 7 and fr == 903900000 + 200000 * ch):
            raise MetadataError("channel %d / freq %d is off the sub-band 2 plan" % (ch, fr))

    if dense_rows and not matched:
        raise MetadataError("no adr_uplink frame matched a network_stats frame in this "
                            "window -- the SF agreement check would have checked nothing")
    sfs = [int(u["sf"]) for u in ups]
    bws = [int(u["bw_hz"]) for u in ups]
    chans = [int(u["channel"]) for u in ups]
    toas = [lora_toa_ms(int(u["sf"]), int(u["bw_hz"]), int(u["phy_len"])) for u in ups]
    fcs = [int(u["fcnt"]) for u in ups]
    rssi = [float(d["rssi"]) for d in dense_rows]

    # Inter-arrival uses _time, which is rxInfo.nsTime ONLY when ts_src == 0 (2.3).
    iat_ok = len(ups) > 1 and all(int(u.get("ts_src", -1)) == 0 for u in ups)
    gaps = ([(b["_time"] - a["_time"]).total_seconds() for a, b in zip(ups, ups[1:])]
            if iat_ok else [])
    if gaps:
        m = sum(gaps) / len(gaps)
        sd = math.sqrt(sum((g - m) ** 2 for g in gaps) / len(gaps))
    else:
        m = sd = None
    rv = None
    if len(rssi) > 1:
        rm = sum(rssi) / len(rssi)
        rv = sum((x - rm) ** 2 for x in rssi) / len(rssi)

    return {
        "meta_sf_mode": _mode(sfs),
        "meta_bw_khz_mode": _mode(bws) // 1000,
        "meta_toa_ms_mean": round(sum(toas) / len(toas), 3),
        "meta_channels_used": len(set(chans)),
        "meta_channel_max_share": round(max(chans.count(c) for c in set(chans)) / float(len(chans)), 4),
        "meta_iat_mean_s": round(m, 4) if m is not None else None,
        "meta_iat_sd_s": round(sd, 4) if sd is not None else None,
        "meta_rssi_var": round(rv, 4) if rv is not None else None,
        # Modular: a 65535 -> 0 wrap is a gap of 1, not -65535 (DEC-062).
        "meta_fcnt_gap_max": max([(b - a) % 65536 for a, b in zip(fcs, fcs[1:])] or [1]),
        "meta_payload_len_mode": _mode([int(u["phy_len"]) - 13 - int(u["fopts_len"]) for u in ups]),
    }


def selftest_metadata():
    fails = []

    def chk(name, got, exp):
        ok = got == exp
        print("  %-58s %-14r %s" % (name, got, "ok" if ok else "EXPECTED %r" % (exp,)))
        if not ok:
            fails.append(name)

    chk("ToA SF7/125k, 21 B (fleet uplink)", round(lora_toa_ms(7, 125000, 21), 1), 56.6)
    chk("ToA SF10/125k, 21 B (attack node at DR0)", round(lora_toa_ms(10, 125000, 21), 1), 370.7)
    t0 = dt.datetime(2026, 9, 24, 21, 0, tzinfo=dt.timezone.utc)
    ups = [{"_time": t0 + dt.timedelta(seconds=30 * i), "sf": 7, "bw_hz": 125000,
            "channel": i % 8, "freq_hz": 903900000 + 200000 * (i % 8), "phy_len": 21,
            "fopts_len": 0, "fcnt": i + 1, "ts_src": 0} for i in range(30)]
    dense = [{"frame_counter": i + 1, "spreading_factor": 7, "rssi": -80.0} for i in range(30)]
    m = uplink_metadata_features(ups, dense)
    chk("payload length = phy_len - 13 - fopts_len", m["meta_payload_len_mode"], 8)
    chk("eight channels, max share 4/30", (m["meta_channels_used"], m["meta_channel_max_share"]), (8, 0.1333))
    chk("cadence 30 s, zero spread", (m["meta_iat_mean_s"], m["meta_iat_sd_s"]), (30.0, 0.0))
    chk("constant RSSI, zero variance", m["meta_rssi_var"], 0.0)
    ups2 = [dict(u, ts_src=1) if i == 3 else u for i, u in enumerate(ups)]
    chk("one frame not on nsTime -> no inter-arrival", uplink_metadata_features(ups2, dense)["meta_iat_sd_s"], None)
    for name, bad_up, bad_dense in (
            ("sf writers disagree -> raises", ups, [dict(dense[0], spreading_factor=10)] + dense[1:]),
            ("freq off the channel plan -> raises", [dict(ups[0], freq_hz=904000000)] + ups[1:], dense),
            ("pre-DEC-040 row without sf -> raises", [dict(ups[0], sf=None)] + ups[1:], dense)):
        try:
            uplink_metadata_features(bad_up, bad_dense)
            chk(name, "no raise", "raise")
        except MetadataError:
            chk(name, "raise", "raise")
    upw = [dict(u, fcnt=(65530 + i) % 65536) for i, u in enumerate(ups[:12])]
    dw = [dict(d, frame_counter=65530 + i) for i, d in enumerate(dense[:12])]   # 32-bit
    mw = uplink_metadata_features(upw, dw)
    chk("across a wrap: 16-bit vs 32-bit counters still match", mw["meta_payload_len_mode"], 8)
    chk("across a wrap: 65535 -> 0 is a gap of 1", mw["meta_fcnt_gap_max"], 1)
    try:
        uplink_metadata_features(ups[:5], [dict(d, frame_counter=d["frame_counter"] + 900) for d in dense[:5]])
        chk("no frame matched -> raises", "no raise", "raise")
    except MetadataError:
        chk("no frame matched -> raises", "raise", "raise")
    print("\nMETADATA SELFTEST %s" % ("FAIL: " + ", ".join(fails) if fails else "PASS"))
    return 1 if fails else 0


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
    # Frame identity, not just count, since DEC-060: fixtures carry f_cnt and a time.
    T0 = _at(2026, 8, 30, 3, 0, 0, UTC)
    dense = [{"device_eui": STM32_NODE1, "_time": T0, "frame_counter": 7},
             {"device_eui": ZERO_EUI, "_time": T0, "frame_counter": 7}]
    sparse = [{"dev_eui": STM32_NODE1, "_measurement": "adr_uplink", "fcnt": 7, "_time": T0},
              {"dev_eui": ZERO_EUI, "_measurement": "adr_uplink", "fcnt": 7, "_time": T0}]
    d, s, rep = normalise_device_key(dense, sparse)
    chk("renamed device_eui -> dev_eui", rep["renamed"], 2)
    chk("zero-EUI dropped from dense", rep["zero_eui_dropped_dense"], 1)
    chk("zero-EUI dropped from sparse", rep["zero_eui_dropped_sparse"], 1)
    chk("frames agree after filtering", (rep["count_agreement"]["unexplained"],
                                         rep["count_agreement"]["stale"]), ([], []))
    try:
        normalise_device_key([], sparse)
        chk("empty dense raises (DEC-029)", False, True)
    except JoinGuardError:
        chk("empty dense raises (DEC-029)", True, True)
    try:
        normalise_device_key([{"device_eui": STM32_NODE1, "_time": T0, "frame_counter": 7}],
                             [{"dev_eui": STM32_NODE1, "_measurement": "adr_uplink", "fcnt": 7, "_time": T0},
                              {"dev_eui": STM32_NODE1, "_measurement": "adr_uplink", "fcnt": 8, "_time": T0}])
        chk("unregistered frame divergence raises", False, True)
    except JoinGuardError:
        chk("unregistered frame divergence raises", True, True)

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
    chk("diag_window_span_s (window span, not session age)", sf["diag_window_span_s"], 60.0)

    print("\nSELFTEST %s" % ("FAILED: %s" % fails if fails else "PASS"))
    return 1 if fails else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--selftest-metadata", action="store_true")
    a = ap.parse_args()
    if a.selftest_metadata:
        sys.exit(selftest_metadata())
    if a.selftest:
        sys.exit(selftest())
    ap.print_help()
