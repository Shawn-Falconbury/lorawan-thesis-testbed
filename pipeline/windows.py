#!/usr/bin/env python3
"""Device-time-window builder and the G2 window-length sweep.

Consumes influx.py, labels with groundtruth.py, and emits one row per device per
window -- the DEC-006 unit of observation. G2 sweeps 5 / 15 / 60 min. 6 hr is dropped:
the attack dilutes past uselessness.

THREE CHOICES MADE HERE, ALL OF WHICH CHANGE THE ANSWER
=======================================================

1. WINDOWS ARE ANCHORED TO SESSION START, NOT WALL CLOCK.

   DEC-017 requires episode length to be an exact multiple of window length so each
   episode yields exactly ONE window containing the session start plus a known count of
   others. That property only holds if the window grid begins at the session start.
   On a wall-clock grid a 70-minute arm beginning at 23:22:27 straddles the boundaries
   and the session-start window drifts across the sweep -- so window length and stratum
   size would move together and the two sweeps would contaminate each other, which is
   precisely what DEC-017 says to avoid.

   For a benign node that never rejoins there is one session, so this degrades to
   anchoring on its first observed frame. Set anchor="wallclock" to compare.

2. PARTIAL TRAILING WINDOWS ARE DROPPED, AND COUNTED.

   Run 003 arms are 70 min. That is an exact multiple of 5 min (14 windows) but NOT of
   15 or 60, which leave a 10-minute remainder. A 10-minute window scored against
   60-minute windows has different variance in every count feature, so keeping it would
   put a systematically noisier row in one arm of the comparison. Dropped and reported,
   never silently absorbed.

3. EXCLUSIONS MUST BE BYPASSED EXPLICITLY, BY NAME, WITH A COUNT.

   Run 003 is excluded from the baseline by E-011 as KIND_EXPERIMENT -- a real
   observation of the wrong population. G2 wants exactly that population. So the caller
   names the entries it is deliberately consuming and the report states how many rows
   each admitted. A blanket "ignore exclusions for this build" flag would make an
   accidental inclusion look identical to a deliberate one.

FEATURE SOURCING, WHERE IT IS NOT OBVIOUS
=========================================
linkadr_exchange_count comes from adr_downlink.linkadr_count, NOT from counting
adr_control rows. Two LinkADRReq in one US915 downlink share dev_eui, cmd and write
timestamp, so InfluxDB keeps only the last -- adr_control undercounts by one per
multi-LinkADR downlink, measured at 4 lost across Run 003. See influx.py hazard 2.

dr_gap needs the ACTUAL data rate, which no collector measurement carries. It is
derived from network_stats.spreading_factor: US915 uplink DR0..DR3 are SF10..SF7 at
125 kHz, so dr = 10 - sf. That is server-observable, unlike device-side rfpower, which
arrives over USB and must never reach a model.
"""
import argparse
import bisect
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import influx
from features import (stratum, defy_flag, apply_e006, session_features, ATTACK_CAPABLE,
                      downlink_shape_features, uplink_metadata_features)
from exclusions import EXCLUSIONS, ALL_DEVICES, KIND_DEVICE
from groundtruth import load, summarise, attach_defy
from join import normalise_device_key

CANON = influx.CANON_KEY


def dr_from_sf(sf):
    """US915 uplink: DR0=SF10, DR1=SF9, DR2=SF8, DR3=SF7, all BW125."""
    sf = int(sf)
    return 10 - sf if 7 <= sf <= 10 else None


# ---------------------------------------------------------------- binning
# DEC-057. How far before the window end a session's last frame may fall and the final
# window still count as COMPLETE, in units of that session's median inter-uplink gap.
# The old rule (1 s) dropped the third window of every 90-uplink Phase 2 arm -- uplink
# 90 lands at 89 x 30 = 2,670 s against a 2,700 s window end -- and that window holds
# the ADRACKReq keepalive, so the DEC-027 sustained-regime headline had no data.
PARTIAL_CADENCE_FACTOR = 1.5


def _median_gap(rs):
    gaps = sorted((b["_time"] - a["_time"]).total_seconds() for a, b in zip(rs, rs[1:]))
    if not gaps:
        return None
    m = len(gaps) // 2
    return gaps[m] if len(gaps) % 2 else (gaps[m - 1] + gaps[m]) / 2.0


def is_partial(last_frame, window_end, median_gap):
    """A final window is partial when the data stops more than 1.5 cadences short of its
    end (DEC-057). A session with one frame has no cadence: fall back to the strict rule.
    """
    slack = (dt.timedelta(seconds=PARTIAL_CADENCE_FACTOR * median_gap)
             if median_gap else dt.timedelta(seconds=1))
    return last_frame < window_end - slack


def bin_windows(rows, window_secs, anchor="session", drop_partial=True):
    """Group uplink rows into fixed windows. Returns (windows, report)."""
    groups = {}
    for r in rows:
        k = (r[CANON], r["session_id"]) if anchor == "session" else (r[CANON], None)
        groups.setdefault(k, []).append(r)

    windows, dropped, kept_by_cadence = [], 0, 0
    for k, rs in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        rs.sort(key=lambda r: r["_time"])
        if anchor == "session":
            base = rs[0]["_time"]
        else:
            t0 = rs[0]["_time"]
            base = t0.replace(minute=0, second=0, microsecond=0)
        span = (rs[-1]["_time"] - base).total_seconds()
        n_full = int(span // window_secs) + 1
        buckets = {}
        for r in rs:
            i = int((r["_time"] - base).total_seconds() // window_secs)
            buckets.setdefault(i, []).append(r)
            r["_wkey"] = (k[1], i)          # DEC-060: for Class A attribution
        last = max(buckets)
        for i in sorted(buckets):
            ws = base + dt.timedelta(seconds=i * window_secs)
            we = ws + dt.timedelta(seconds=window_secs)
            # A window is partial when the data ends more than 1.5 cadences before the
            # window does (DEC-057) -- not merely before it: a session of n uplinks spans
            # n-1 gaps, so its last frame ALWAYS falls one cadence short of an exact multiple.
            partial = (i == last) and is_partial(rs[-1]["_time"], we, _median_gap(rs))
            if (i == last and not partial
                    and rs[-1]["_time"] < we - dt.timedelta(seconds=1)):
                kept_by_cadence += 1
            if partial and drop_partial:
                dropped += 1
                continue
            windows.append({
                CANON: k[0], "session_id": k[1], "w_index": i,
                "w_start": ws, "w_end": we, "uplinks": buckets[i],
            })
    return windows, {"windows": len(windows), "partial_dropped": dropped,
                     "final_kept_by_cadence": kept_by_cadence}


def selftest_partial():
    t0 = dt.datetime(2026, 9, 24, 21, 11, 42, tzinfo=dt.timezone.utc)
    fails = []

    def sess(n, gap, sid="s1"):
        return [{CANON: "dev", "session_id": sid, "_time": t0 + dt.timedelta(seconds=gap * i)}
                for i in range(n)]

    def chk(name, got, exp):
        ok = got == exp
        print("  %-60s %-12r %s" % (name, got, "ok" if ok else "EXPECTED %r" % (exp,)))
        if not ok:
            fails.append(name)

    w, r = bin_windows(sess(90, 30.0), 900)
    chk("90 uplinks @30 s: three windows, none dropped", (len(w), r["partial_dropped"]), (3, 0))
    chk("90 uplinks @30 s: third window kept by cadence", r["final_kept_by_cadence"], 1)
    w, r = bin_windows(sess(140, 30.0), 900)
    chk("140 uplinks @30 s (Run 003): 4 full + 1 truly partial", (len(w), r["partial_dropped"]), (4, 1))
    w, r = bin_windows(sess(80, 30.0), 900)
    chk("80 uplinks @30 s: data stops 5 min short -> dropped", (len(w), r["partial_dropped"]), (2, 1))
    w, r = bin_windows(sess(28, 32.24), 900)
    chk("28 uplinks @32.24 s (sketch cadence): kept", (len(w), r["partial_dropped"]), (1, 0))
    w, r = bin_windows(sess(1, 30.0), 900)
    chk("single frame: no cadence, strict rule drops it", (len(w), r["partial_dropped"]), (0, 1))
    print("\nPARTIAL SELFTEST %s" % ("FAIL: " + ", ".join(fails) if fails else "PASS"))
    return 1 if fails else 0


def attribute_class_a(ups, answer_rows):
    """Assign each downlink-side row to the window of the uplink it ANSWERS (DEC-060).

    LoRaWAN Class A: every downlink follows, and answers, the device's immediately
    preceding uplink (RX1 ~1 s, RX2 ~2 s). Selecting downlinks by timestamp split a
    keepalive across a window boundary whenever the ADRACKReq frame was the last in its
    window: measured on Run 004, 3 of 307 RAK4631-Node2 keepalives had their answer
    0.34-0.51 s past the boundary, and both halves were labelled benign-silent.

    Rows get `_wkey` = the answering uplink's (session_id, w_index); a row with no
    preceding uplink on its device gets None and is counted, never guessed.
    """
    idx = {}
    for u in ups:
        idx.setdefault(u[CANON], []).append((u["_time"], u["_wkey"]))
    for v in idx.values():
        v.sort(key=lambda x: x[0])
    times = dict((k, [x[0] for x in v]) for k, v in idx.items())
    orphans = 0
    for r in answer_rows:
        dev = r.get(CANON)
        j = bisect.bisect_right(times.get(dev, []), r["_time"]) - 1
        if j < 0:
            r["_wkey"] = None
            orphans += 1
        else:
            r["_wkey"] = idx[dev][j][1]
    return {"attributed": len(answer_rows) - orphans, "orphans": orphans}


def session_bounds(uplinks):
    """{session_id: (first_uplink_time, next_session_start_exclusive)}.

    The upper bound of the last session on a device is open, represented as a far-future
    datetime rather than None so callers cannot forget to handle the sentinel.
    """
    FAR = dt.datetime(2100, 1, 1, tzinfo=dt.timezone.utc)
    per_dev = {}
    for u in uplinks:
        per_dev.setdefault(u[CANON], {}).setdefault(u["session_id"], []).append(u["_time"])
    out = {}
    for dev, sess in per_dev.items():
        order = sorted(sess, key=lambda s: min(sess[s]))
        for i, sid in enumerate(order):
            lo = min(sess[sid])
            hi = min(sess[order[i + 1]]) if i + 1 < len(order) else FAR
            out[sid] = (lo, hi)
    return out


# ---------------------------------------------------------------- features
def window_features(w, downlinks, control, dense_by_key, session_bounds, with_metadata=True):
    """One feature row for one device-time-window.

    THE WINDOW IS CLIPPED TO ITS SESSION. Selecting downlinks by device and time alone
    lets the trailing window of one session inhale the NEXT session start burst: Run 003
    episode 1 runs 70 min, its 60-75 min window ends at 00:37, and episode 2 joins at
    00:32:59. Measured before the clip, episode 1 window 4 reported the honest arm
    convergence values -- linkadr 4, txpower_delta 9, datarate_ack 1 -- inside an ATTACK
    window, and the sustained-regime discriminant stopped separating.

    A downlink belongs to whichever session was live when the server sent it, so the
    upper bound is the next session start on that device, exclusive -- not the nominal
    window end. Dropping partial windows hid this rather than fixing it.
    """
    ups = w["uplinks"]
    t0, t1 = w["w_start"], w["w_end"]
    dev = w[CANON]
    s_lo, s_hi = session_bounds[w["session_id"]]
    t0 = max(t0, s_lo)
    t1 = min(t1, s_hi)

    wk = (w["session_id"], w["w_index"])
    if downlinks and "_wkey" in downlinks[0]:          # DEC-060 Class A attribution
        dls = [d for d in downlinks if d[CANON] == dev and d["_wkey"] == wk]
    else:
        dls = [d for d in downlinks if d[CANON] == dev and t0 <= d["_time"] < t1]
    if control and "_wkey" in control[0]:
        ctl = [c for c in control if c[CANON] == dev and c["_wkey"] == wk]
    else:
        ctl = [c for c in control if c[CANON] == dev and t0 <= c["_time"] < t1]
    reqs = sorted([c for c in ctl if c.get("cmd") == "LinkADRReq"], key=lambda c: c["_time"])
    ans = sorted([c for c in ctl if c.get("cmd") == "LinkADRAns"], key=lambda c: c["_time"])

    clean, vals = apply_e006(ups, flag_key="defy")
    defy = defy_flag(dev, str(ups[-1]["defy"]) if ups and ups[-1].get("defy") is not None else None)

    sess = session_features(ups, t0, devaddr_key="session_id")
    # session_features detects a change in the keyed column; session_id is constant
    # within a session-anchored window, so the flag is the window index instead: the
    # first window of a session is the one that contains its start.
    # DEC-060: and only if the session start is GENUINE. A fleet session already running
    # when observation began has a first window but no start in it; labelling it
    # benign-converging would put a false session start into the training set.
    sess["session_start_in_window"] = 1 if any(u.get("session_start_genuine") for u in ups) else 0
    sess_start = sess["session_start_in_window"]

    elicited = any(int(u.get("adr_ack_req", 0)) == 1 for u in ups)
    shape = downlink_shape_features(dls, elicited)

    # Exchange count from the DOWNLINK, never from counting adr_control rows.
    linkadr_exchanges = sum(int(d.get("linkadr_count", 0)) for d in dls)
    nacks = [1 - int(a.get("datarate_ack", 1)) for a in ans]

    txps = [int(r.get("commanded_txpower", 0)) for r in reqs]
    drs = [int(r.get("commanded_dr", 0)) for r in reqs]

    dense_w = [d for d in dense_by_key.get(dev, []) if t0 <= d["_time"] < t1]
    sfs = [dr_from_sf(d["spreading_factor"]) for d in dense_w]
    sfs = [s for s in sfs if s is not None]
    actual_dr = max(set(sfs), key=sfs.count) if sfs else None

    row = {
        CANON: dev, "session_id": w["session_id"], "w_index": w["w_index"],
        "w_start": t0, "w_end": t1,
        "uplinks_in_window": len(ups),
        "defy": defy, "mechanism": ups[-1].get("mechanism") if ups else None,
        "episode": ups[-1].get("episode") if ups else None,
        "e006_clean": 1 if clean else 0, "e006_values": sorted(str(v) for v in vals),

        "adr_exchange_present": 1 if (reqs or ans) else 0,
        "linkadr_exchange_count": linkadr_exchanges,
        "adr_ack_req_in_window": 1 if elicited else 0,
        "nack_ratio": (sum(nacks) / len(nacks)) if nacks else 0.0,
        "datarate_ack_min": min([int(a.get("datarate_ack", 1)) for a in ans]) if ans else None,
        "chmask_ack_min": min([int(a.get("chmask_ack", 1)) for a in ans]) if ans else None,
        "power_ack_min": min([int(a.get("power_ack", 1)) for a in ans]) if ans else None,

        # TX-power family: SESSION-ANCHORED STRATUM ONLY (DEC-037 consequence 1).
        # Outside it the attack arm receives no LinkADRReq at all (DEC-009 backoff), so
        # the feature is undefined rather than missing -- and a model that treats
        # missingness as a category would separate on the ABSENCE, not on TX power.
        # Same trap as dr_gap. The sentinel is adr_exchange_present, per section 2.3.
        "txpower_final": (txps[-1] if txps else None) if sess_start else None,
        # RETIRED as a model feature, kept as a diagnostic. Benign keepalive windows
        # give delta 0 BY CONSTRUCTION -- the keepalive LinkADRReq re-states the
        # converged value rather than stepping -- colliding with the attack value of 0.
        # A colliding axis is not inert: it pulls the two populations together under an
        # RBF kernel. Measured attack 0 and 2 against benign 0, 7 and 9 (DEC-037).
        "diag_txpower_delta": (txps[-1] - txps[0]) if txps else None,
        # Also diagnostic: counted from adr_control, which DEC-036 shows undercounts by
        # one per multi-LinkADR downlink. linkadr_exchange_count supersedes it.
        "diag_burst_len": len(reqs),
        "commanded_dr": drs[-1] if drs else None,
        "actual_dr": actual_dr,
        "dr_gap": (drs[-1] - actual_dr) if (drs and actual_dr is not None) else None,
    }
    row.update(sess)
    row.update(shape)
    # Feature Spec 2.2 (DEC-058). with_metadata=False exists for ONE purpose: re-running
    # the G2 sweep on Run 003, which predates DEC-040 and has no radio fields. It is
    # named, not defaulted, so a Phase 3 build cannot drop the family by accident.
    if with_metadata:
        row.update(uplink_metadata_features(ups, dense_w))
    row["stratum"] = stratum(defy, bool(row["session_start_in_window"]),
                             bool(row.get("dl_present")))
    return row


# ------------------------------------------------- what a model is allowed to see
# An explicit allowlist, not a denylist. Every feature that reached a model in this
# study had to be named here first. The three things this prevents have each already
# happened once in some form:
#
#   1. A LABEL leaking in as a feature. defy, mechanism, episode and stratum are ground
#      truth; a model that sees them scores perfectly and means nothing.
#   2. A feature the DETECTOR CANNOT ACTUALLY OBSERVE. Device-side rfpower arrives over
#      the AT interface on USB. It corroborates the server-side discriminant beautifully
#      and a network-server detector cannot see it (Run 003).
#   3. A feature MEASURED NOT TO SEPARATE being shipped anyway. diag_txpower_delta
#      collides at 0 on both arms (DEC-037) and actively degrades an RBF boundary.

# FEATURE FAMILIES (Analysis Plan model matrix; DEC-056 evaluates each alone and jointly).
# Feature Specification 2.2 -- uplink metadata. uplinks_in_window moved here from the
# control list: it is a count of uplinks, not a control-plane observation.
FAMILY_METADATA = [
    "uplinks_in_window",
    "meta_sf_mode",
    "meta_bw_khz_mode",
    "meta_toa_ms_mean",
    "meta_channels_used",
    "meta_channel_max_share",
    "meta_iat_mean_s",
    "meta_iat_sd_s",
    "meta_rssi_var",
    "meta_fcnt_gap_max",
    "meta_payload_len_mode",
]

# Feature Specification 2.1 + 2.1a + 2.1b -- control plane, uplink and downlink side.
FAMILY_CONTROL = [
    "adr_exchange_present",
    "linkadr_exchange_count",
    "adr_ack_req_in_window",
    "nack_ratio",
    "datarate_ack_min",
    "chmask_ack_min",
    "power_ack_min",
    "txpower_final",
    "commanded_dr",
    "actual_dr",
    "dr_gap",
    "session_start_in_window",
    "dl_present",
    "dl_fopts_len",
    "dl_mac_count",
    "dl_linkadr_count",
    "dl_bare_at_adrackreq",
]

FAMILIES = {
    "metadata": FAMILY_METADATA,
    "control": FAMILY_CONTROL,
    "joint": FAMILY_METADATA + FAMILY_CONTROL,
}
MODEL_FEATURES = FAMILIES["joint"]

NEVER_MODEL = dict([
    ("defy", "ground truth (DEC-010)"),
    ("mechanism", "ground truth"),
    ("episode", "ground truth"),
    ("gt_devaddr", "ground truth"),
    ("stratum", "the label itself"),
    ("e006_clean", "an exclusion decision, not an observation"),
    ("e006_values", "an exclusion decision, not an observation"),
    ("session_id", "an identifier; would leak device and run"),
    ("rfpower", "device-side, over USB -- a network-server detector cannot see it"),
    ("diag_txpower_delta", "measured NOT to separate at window level (DEC-037)"),
    ("diag_burst_len", "undercounts via the DEC-036 collapse; superseded by "
                       "linkadr_exchange_count"),
    ("diag_window_span_s", "window span, not session age; near-constant (DEC-061)"),
    ("secs_since_session_start", "REMOVED DEC-061 -- measured window span under a "
                                 "session-age name; session_start_in_window carries the signal"),
])

# DEC-037 consequence 3. The ablation target is actual_dr, NOT dr_gap alone: dr_gap is
# undefined on the attack arm (no LinkADRReq, so no commanded_dr) and separates only as
# None-versus-0, which is separation on MISSINGNESS. Removing dr_gap while leaving
# actual_dr in place would leave the confound entirely intact.
DR_ABLATION = ("actual_dr", "dr_gap", "commanded_dr",
               # DEC-058: the metadata family's direct DR features. SF IS the data rate
               # (US915 DR0..3 = SF10..7 at 125 kHz), and time-on-air is a function of it.
               # Measured Run 005: meta_sf_mode is 7 on all 180 honest windows and 10 on
               # all 180 attack windows -- the same total confound as actual_dr.
               "meta_sf_mode", "meta_bw_khz_mode", "meta_toa_ms_mean")

# DEC-058: features that carry the data rate or ADR TX-power state INDIRECTLY and
# cannot be ablated without removing the family's substance. Tagged, reported, and
# evaluated both ways -- never silently treated as DR-free. Measured Run 005,
# session-start window: meta_iat_sd_s honest 0.055-0.058 s vs attack 0.003-0.006 s
# (one gap shortened by the SF10->SF7 airtime step); meta_rssi_var honest median 1.68
# vs attack 0.20 (ADR TX-power steps); uplinks_in_window shifts with the same step.
DR_COUPLED_INDIRECT = ("meta_iat_mean_s", "meta_iat_sd_s", "meta_rssi_var",
                       "uplinks_in_window")


def model_matrix(rows, ablate_dr=False, family="joint", ablate_indirect=False):
    """Restrict feature rows to the allowlist. Raises if a barred key is present.

    Ablation removes the FEATURE, not the CONFOUND. Downlink shape and DR state are
    perfectly correlated across all 8 keepalive events in this testbed, so an ablated
    result shows the detector does not NEED DR features -- it cannot show the detector
    would survive where DR features fail. That claim rests on the structural argument
    and is not measurable here (DEC-016, OPEN-J).
    """
    if family not in FAMILIES:
        raise ValueError("family must be one of %s" % sorted(FAMILIES))
    keep = [f for f in FAMILIES[family]
            if not (ablate_dr and f in DR_ABLATION)
            and not (ablate_indirect and f in DR_COUPLED_INDIRECT)]
    out = []
    for r in rows:
        leaked = sorted(set(r) & set(NEVER_MODEL) & set(keep))
        if leaked:
            raise ValueError(
                "Barred key(s) in the model feature set: %s" % ", ".join(
                    "%s (%s)" % (k, NEVER_MODEL[k]) for k in leaked))
        out.append(dict((f, r.get(f)) for f in keep))
    return out, {"family": family, "n_features": len(keep),
                 "ablated": sorted(set(FAMILIES[family]) - set(keep))}


# ---------------------------------------------------------------- build
def build(qa, start, stop, window_secs, dev_eui, gt_path, gt_host,
          admit_exclusions=(), anchor="session", drop_partial=True, with_metadata=True):
    ups = influx.fetch_uplinks(qa, start, stop, dev_eui)
    dls = influx.fetch_downlinks(qa, start, stop, dev_eui)
    ctl = influx.fetch_adr_control(qa, start, stop, dev_eui)
    dense = influx.fetch_dense(qa, start, stop, dev_eui)

    dense, sparse, jrep = normalise_device_key(dense, ups + ctl + dls)
    rec = influx.reconcile_linkadr(dls, ctl, strict=True)

    admitted = {}
    for e in EXCLUSIONS:
        if e.eid in admit_exclusions:
            admitted[e.eid] = sum(1 for u in ups if e.covers(u.get(CANON), u.get("_time")))

    influx.assign_sessions(ups)
    gt = summarise(load(gt_path, gt_host))
    grep = attach_defy(ups, gt)

    wins, brep = bin_windows(ups, window_secs, anchor, drop_partial)
    arep = attribute_class_a(ups, dls + ctl)
    dense_by_key = {}
    for d in dense:
        dense_by_key.setdefault(d[CANON], []).append(d)

    bounds = session_bounds(ups)
    rows = [window_features(w, dls, ctl, dense_by_key, bounds, with_metadata) for w in wins]
    return rows, {"join": jrep, "linkadr": rec, "groundtruth": grep,
                  "binning": brep, "exclusions_admitted": admitted, "class_a": arep}


# ---------------------------------------------------------------- baseline (label-free)
def _intersects(e, dev, a, b):
    """Does exclusion e cover device dev anywhere in [a, b)?"""
    if e.scope is not ALL_DEVICES and dev not in e.scope:
        return False
    return (e.start is None or e.start < b) and (e.end is None or e.end >= a)


def build_baseline(qa, start, stop, devices, window_secs=900, drop_partial=True,
                   with_metadata=True):
    """Window the BENIGN FLEET without ground truth (DEC-060). Returns (rows, report).

    build() always attaches a ground-truth file, because the attack node's label is
    MEASURED (DEC-010). A fleet node's label is not measured; it is 0 by construction
    (defy_flag, DEC-020). So this path takes no ground truth -- and for that reason it
    REFUSES the attack node outright rather than defaulting it to benign.

    Exclusions are APPLIED here, at window level: a window whose span intersects any
    exclusion covering its device is dropped whole and counted by entry. Dropping only
    the covered rows would leave a short window whose uplink count and metadata carry
    the exclusion as a feature. A device under a KIND_DEVICE exclusion is refused.
    """
    rows_out = []
    report = {"devices": {}}
    for dev in devices:
        if dev in ATTACK_CAPABLE:
            raise ValueError("%s is attack-capable; its label is measured, not assumed. "
                             "Use build() with its ground truth." % dev)
        retired = [e.eid for e in EXCLUSIONS if e.kind == KIND_DEVICE and dev in e.scope]
        if retired:
            raise ValueError("%s is out of the dataset (%s)" % (dev, ", ".join(retired)))

        ups = influx.fetch_uplinks(qa, start, stop, dev)
        dls = influx.fetch_downlinks(qa, start, stop, dev)
        ctl = influx.fetch_adr_control(qa, start, stop, dev)
        dense = influx.fetch_dense(qa, start, stop, dev)
        if not ups:
            raise ValueError("%s: no uplinks in %s..%s -- absence is not a quiet node"
                             % (dev, start, stop))
        dense, _sparse, jrep = normalise_device_key(dense, ups + ctl + dls)
        rec = influx.reconcile_linkadr(dls, ctl, strict=True)

        srep = {}
        influx.assign_sessions(ups, report=srep)
        wins, brep = bin_windows(ups, window_secs, "session", drop_partial)
        arep = attribute_class_a(ups, dls + ctl)

        kept, dropped = [], {}
        for w in wins:
            hits = [e.eid for e in EXCLUSIONS if _intersects(e, dev, w["w_start"], w["w_end"])]
            if hits:
                for h in hits:
                    dropped[h] = dropped.get(h, 0) + 1
                continue
            kept.append(w)

        dense_by_key = {}
        for d in dense:
            dense_by_key.setdefault(d[CANON], []).append(d)
        bounds = session_bounds(ups)
        rows = [window_features(w, dls, ctl, dense_by_key, bounds, with_metadata) for w in kept]
        if any(r["defy"] != 0 for r in rows):
            raise AssertionError("%s: a baseline window carries defy != 0" % dev)
        rows_out.extend(rows)
        report["devices"][dev] = {
            "uplinks": len(ups), "windows": len(rows), "binning": brep,
            "exclusion_windows_dropped": dropped, "sessions": len(bounds),
            "genuine_session_starts": sum(1 for u in ups if u.get("session_start_genuine")),
            "wraps": len(srep.get("wraps", [])), "linkadr": rec.get(dev), "join": jrep,
            "class_a": arep,
        }
    return rows_out, report


def sweep(gt_path, gt_host, lengths=(300, 900, 3600)):
    start, stop, node2 = influx.RUN003
    qa = influx.query_api()
    print("G2 window-length sweep -- Run 003, STM32-Node2, session-anchored\n")
    for secs in lengths:
        rows, rep = build(qa, start, stop, secs, node2, gt_path, gt_host,
                          admit_exclusions=("E-011",), with_metadata=False)   # pre-DEC-040
        strata = {}
        for r in rows:
            strata[r["stratum"]] = strata.get(r["stratum"], 0) + 1
        allzero = sum(1 for r in rows if r["linkadr_exchange_count"] == 0
                      and not r["adr_ack_req_in_window"])
        print("=== %d min ===" % (secs // 60))
        print("  windows %d   partial dropped %d   E-011 rows admitted %d"
              % (len(rows), rep["binning"]["partial_dropped"],
                 rep["exclusions_admitted"].get("E-011", 0)))
        print("  strata: %s" % strata)
        print("  windows with NO control-plane evidence at all: %d (%.0f%%)"
              % (allzero, 100.0 * allzero / len(rows) if rows else 0))
        print("  E-006 unclean: %d" % sum(1 for r in rows if not r["e006_clean"]))
        print()
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--selftest-partial", action="store_true")
    ap.add_argument("--gt-host", default="pi3")
    ap.add_argument("--gt-path",
                    default="lorawan-data/runs/2026-08-30-run-003/adr_abuse_groundtruth_run003.jsonl")
    a = ap.parse_args()
    if a.selftest_partial:
        sys.exit(selftest_partial())
    if a.sweep:
        sys.exit(sweep(a.gt_path, a.gt_host))
    print(__doc__)
