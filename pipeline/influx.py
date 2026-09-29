#!/usr/bin/env python3
"""InfluxDB query layer -- the only place the pipeline talks to the database.

Everything downstream (join.py, features.py) consumes plain lists of dicts with
`_time` (tz-aware UTC datetime), a device key, `_measurement`, and flattened fields.
Nothing downstream imports influxdb_client. That keeps features.py --selftest able to
run offline with no database, which is what made every guard in it testable.

RUNS ON DEB1. Not a choice: pi3 has no thesis-env, no influxdb_client, and cannot
reach DEB1:8086 (measured 2026-08-30, connect timed out). DEC-002 already places
analysis on the network-server host; DEC-015's frozen environment only exists there.

------------------------------------------------------------------------------
THREE HAZARDS THIS MODULE EXISTS TO CONTAIN
------------------------------------------------------------------------------

1. adr_control raw field records are NOT exchanges.
   Each LinkADRAns writes 6 fields, each LinkADRReq writes 5. count() on the
   unpivoted series is meaningless -- it produced the retracted "104" figure in
   Feature Specification section 1. Records are reconstructed by grouping on
   (_time, cmd) and the field set of every group is ASSERTED complete.

2. Pivoting on _time alone COLLAPSES multiple LinkADRReq sharing one downlink,
   and so does InfluxDB itself. US915 sends multiple LinkADRReq per downlink
   (channel-mask blocks). Point identity in InfluxDB 2.x is
   measurement + tagset + timestamp + field key, and both commands carry the same
   dev_eui, the same cmd="LinkADRReq" tag and the same write timestamp -- so the
   SECOND WRITE OVERWRITES THE FIRST and adr_control is short by one record per
   multi-LinkADR downlink.

   MEASURED on Run 003, STM32-Node2, 2026-08-29T23:00Z..2026-08-30T04:30Z:

       SUM(adr_downlink.linkadr_count) = 20
       COUNT(adr_control LinkADRReq)   = 16
       LOST                            =  4

   The four are the second command of each honest keepalive downlink
   (fopts_len=10, linkadr_count=2) at 01:07:00, 01:39:30, 03:28:03, 04:00:33.

   Two consequences, and they point opposite ways:

   a. txpower_delta and commanded_dr are NOT polluted. Last-write-wins means the
      surviving record is the LAST LinkADRReq, which is the operative one
      (chmask=0xFF00, dr=3, txp=10). The documented "take the last" rule is being
      satisfied by accident. Verified: every surviving record carries chmask=65280,
      never the chmask=2 channel-65 block.
   b. ANY COUNT OF EXCHANGES TAKEN FROM adr_control UNDERCOUNTS, silently.
      linkadr_exchange_count is a section 2.1 feature. It must be sourced from
      adr_downlink.linkadr_count, which is written once per downlink and cannot
      collide. reconcile_linkadr() asserts the two agree, and where they do not it
      requires the entire shortfall to be attributable to multi-LinkADR downlinks --
      so a shortfall from any OTHER cause stops the build instead of blending in.

3. network_stats is the only measurement tagged `device_eui`. It is returned WITH
   THAT KEY INTACT so that join.normalise_device_key() performs the DEC-029 rename.
   Renaming it here would move the rename out of its one guarded function and
   silently defeat the guard.

------------------------------------------------------------------------------
SESSION IDENTITY
------------------------------------------------------------------------------
There is NO devaddr field anywhere in InfluxDB -- not on adr_uplink, adr_control,
adr_downlink or network_stats (all four schemas checked 2026-08-30). DEC-017 permits
either signal: "a DevAddr change OR an f_cnt_up reset". Only the reset is available,
so assign_sessions() derives session_id from fcnt-reset runs.

A decrease is NOT always a reset. f_cnt is 16-bit here and wraps 65535 -> 0 roughly
every 23 days at a 30 s cadence; a wrap continues the session (DEC-056). Any decrease
that is neither a wrap nor a restart near zero stops the build.

The subtle part is the FIRST session. A pure "fcnt decreased" test finds only the
INTERIOR boundaries -- Run 003 has four episodes and only three decreases. Missing a
session start silently reclassifies an attack-active window as attack-quiescent, which
is the stratum DEC-026 names the headline honesty problem. So a device's first
observed frame opens a session by rule, not by inference.

session_id is therefore a SYNTHETIC counter, not a DevAddr. Cross-checked against
ground truth for Run 003, where the real DevAddrs are known (0070BA42, 00C4FD56,
005D9B89, 0052611A): four sessions, four DevAddrs, boundaries must agree.
"""
import os
import sys
import datetime as dt

# Device identifiers come from the UNTRACKED roster, never inlined here. The
# secrets gate matches DevEUIs by VALUE against that file, and it scans tracked
# files -- so a literal in a NEW file passes a gate run before `git add` and
# fails one run after. Gate the staged tree, not the tree you are about to stage.
from roster import STM32_NODE2

BUCKET = "lorawan-metrics"
ORG = "thesis-research"
URL = os.environ.get("INFLUX_URL", "http://localhost:8086")
TOKEN_FILE = os.environ.get("INFLUX_TOKEN_FILE", os.path.expanduser("~/.influxdb_token"))

DENSE_MEASUREMENT = "network_stats"
DENSE_KEY = "device_eui"
CANON_KEY = "dev_eui"

# Exact field sets. A group missing one of these is a partial write, not an exchange.
REQ_FIELDS = {"commanded_dr", "commanded_txpower", "chmask", "nbtrans", "fcnt"}
ANS_FIELDS = {"status", "chmask_ack", "datarate_ack", "power_ack", "nack", "fcnt"}
UPLINK_FIELDS = {"ack", "adr", "adr_ack_req", "fcnt", "fopts_len", "fport",
                 "linkadr_count", "mac_count", "mtype", "phy_len"}
DOWNLINK_FIELDS = {"ack", "adr", "fcnt", "fopts_len", "fpending", "fport",
                   "linkadr_count", "mac_count", "mtype", "phy_len"}
DENSE_FIELDS = {"f_port", "frame_counter", "rssi", "snr", "spreading_factor"}

# DEC-040, 2026-08-30. Added to adr_uplink / adr_downlink partway through the study, so
# rows on either side of that boundary carry DIFFERENT field sets and BOTH are valid.
# They are OPTIONAL rather than expected: requiring them would reject every pre-boundary
# row (including all of Run 003, which the --verify reconciliation depends on), and
# adding them to `expect` on the old rows is not possible retroactively -- the Redis
# frame stream caps at 10 frames per device, so the values are simply gone.
# Absence here means "written before the collector recorded radio metadata", which is
# information, and ts_src distinguishes the clock in the rows that do carry them.
RADIO_FIELDS = {"freq_hz", "channel", "sf", "bw_hz", "ts_src"}


class InfluxLayerError(RuntimeError):
    pass


def _token():
    try:
        with open(TOKEN_FILE) as fh:
            return fh.read().strip()
    except IOError as exc:
        raise InfluxLayerError(
            "No InfluxDB token at %s. Set INFLUX_TOKEN_FILE. The token is never "
            "committed and never inlined." % TOKEN_FILE)


def query_api():
    from influxdb_client import InfluxDBClient
    return InfluxDBClient(url=URL, token=_token(), org=ORG).query_api()


def _iso(t):
    if isinstance(t, str):
        return t
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _raw(qa, measurement, start, stop, key, dev_eui=None):
    """Return raw unpivoted field records. Never counted -- always regrouped."""
    if hasattr(qa, "frozen_raw"):             # DEC-056: frozen export, same record shape
        return qa.frozen_raw(measurement, start, stop, key, dev_eui)
    pred = 'r._measurement=="%s"' % measurement
    if dev_eui:
        pred += ' and r.%s=="%s"' % (key, dev_eui)
    flux = ('from(bucket:"%s")|>range(start:%s,stop:%s)|>filter(fn:(r)=>%s)'
            % (BUCKET, _iso(start), _iso(stop), pred))
    out = []
    for table in qa.query(flux):
        for rec in table.records:
            out.append({
                "_time": rec.get_time(),
                "_field": rec.values["_field"],
                "_value": rec.get_value(),
                "key": rec.values.get(key),
                "cmd": rec.values.get("cmd"),
                "gateway_id": rec.values.get("gateway_id"),
            })
    return out


def _regroup(raw, measurement, key_name, expect, group_extra=(), optional=frozenset()):
    """Rebuild point-level rows from raw field records.

    Grouping is on (device, _time, *group_extra) -- NOT on _time alone. Asserts each
    group carries the complete expected field set, so a partial write surfaces as an
    error rather than as a row with a plausible-looking missing value.
    """
    groups = {}
    for r in raw:
        gk = (r["key"], r["_time"]) + tuple(r.get(e) for e in group_extra)
        groups.setdefault(gk, {})[r["_field"]] = r["_value"]
    rows = []
    partial = []
    for gk in sorted(groups, key=lambda g: (str(g[0]), g[1])):
        fields = groups[gk]
        missing = expect - set(fields)
        unknown = set(fields) - expect - optional
        if missing or unknown:
            partial.append((gk, {"missing": sorted(missing), "unknown": sorted(unknown)}))
            continue
        row = {"_measurement": measurement, key_name: gk[0], "_time": gk[1]}
        for i, e in enumerate(group_extra):
            row[e] = gk[2 + i]
        for f, v in fields.items():
            row[f] = int(v) if isinstance(v, float) and float(v).is_integer() else v
        rows.append(row)
    if partial:
        raise InfluxLayerError(
            "%s: %d group(s) with a bad field set, e.g. %r. MISSING means a write was "
            "torn; UNKNOWN means the collector schema changed and this module was not "
            "updated -- add the new fields to the measurement's optional set (see "
            "RADIO_FIELDS / DEC-040) rather than widening `expect`, which would reject "
            "every pre-change row. Not silently dropped either way."
            % (measurement, len(partial), partial[:3]))
    return rows


def fetch_uplinks(qa, start, stop, dev_eui=None):
    raw = _raw(qa, "adr_uplink", start, stop, CANON_KEY, dev_eui)
    return _regroup(raw, "adr_uplink", CANON_KEY, UPLINK_FIELDS, optional=RADIO_FIELDS)


def fetch_downlinks(qa, start, stop, dev_eui=None):
    raw = _raw(qa, "adr_downlink", start, stop, CANON_KEY, dev_eui)
    return _regroup(raw, "adr_downlink", CANON_KEY, DOWNLINK_FIELDS, optional=RADIO_FIELDS)


def fetch_adr_control(qa, start, stop, dev_eui=None):
    """Reconstructed MAC-command records, grouped on (dev_eui, _time, cmd).

    Hazard 2 applies: this is SHORT by one record per multi-LinkADR downlink. Use
    reconcile_linkadr() before treating any count from here as an exchange count.
    """
    raw = _raw(qa, "adr_control", start, stop, CANON_KEY, dev_eui)
    req = _regroup([r for r in raw if r["cmd"] == "LinkADRReq"],
                   "adr_control", CANON_KEY, REQ_FIELDS, group_extra=("cmd",))
    ans = _regroup([r for r in raw if r["cmd"] == "LinkADRAns"],
                   "adr_control", CANON_KEY, ANS_FIELDS, group_extra=("cmd",))
    return sorted(req + ans, key=lambda r: (r[CANON_KEY], r["_time"], r["cmd"]))


def fetch_dense(qa, start, stop, dev_eui=None):
    """network_stats, RETURNED ON device_eui. join.py owns the rename (DEC-029).

    Grouped with gateway_id, because a second live gateway yields one row per uplink
    per gateway and collapsing them would silently halve the dense stream -- the
    known hazard that keeps the spare gateway idle.
    """
    raw = _raw(qa, DENSE_MEASUREMENT, start, stop, DENSE_KEY, dev_eui)
    return _regroup(raw, DENSE_MEASUREMENT, DENSE_KEY, DENSE_FIELDS,
                    group_extra=("gateway_id",))


def reconcile_linkadr(downlinks, adr_control_rows, strict=True):
    """Hazard 2, made loud.

    Compares SUM(adr_downlink.linkadr_count) against COUNT(adr_control LinkADRReq)
    per device. A shortfall is EXPECTED and is not itself an error -- but it must be
    fully explained by downlinks carrying linkadr_count >= 2. Any residue is a
    different fault and stops the build.
    """
    report = {}
    devs = {r[CANON_KEY] for r in downlinks} | {r[CANON_KEY] for r in adr_control_rows}
    for dev in sorted(devs):
        dls = [d for d in downlinks if d[CANON_KEY] == dev]
        expected = sum(int(d.get("linkadr_count", 0)) for d in dls)
        stored = len([r for r in adr_control_rows
                      if r[CANON_KEY] == dev and r.get("cmd") == "LinkADRReq"])
        # Each downlink can contribute at most ONE surviving adr_control record.
        explainable = sum(int(d.get("linkadr_count", 0)) - 1
                          for d in dls if int(d.get("linkadr_count", 0)) >= 2)
        residue = (expected - stored) - explainable
        report[dev] = {"expected": expected, "stored": stored,
                       "collapsed": explainable, "residue": residue}
        if residue != 0 and strict:
            raise InfluxLayerError(
                "%s: adr_control is short by %d LinkADRReq that multi-LinkADR "
                "downlink collapse does NOT explain (expected %d from "
                "adr_downlink.linkadr_count, stored %d, %d explainable). That is a "
                "different fault -- investigate before building."
                % (dev, residue, expected, stored, explainable))
    return report


# 16-bit f_cnt wrap (DEC-056). Measured on the admitted fleet: three wraps, every one
# exactly 65535 -> 0 on consecutive uplinks (STM32-Node1 2026-09-08T09:40Z, HELTEC-V3-Node1
# 2026-09-24T03:31Z, HELTEC-V3-Node2 2026-09-24T06:30Z), and every genuine rejoin across
# 126 joins restarts at f_cnt 0 or 1. WRAP_SLACK tolerates frames lost across the wrap.
FCNT_MOD = 65536
WRAP_SLACK = 64
RESET_MAX = 16


class UnexplainedDecrease(ValueError):
    """An f_cnt decrease that is neither a 16-bit wrap nor a restart near zero."""


def classify_decrease(prev, v):
    """'wrap', 'reset', or raise. Only called when v < prev.

    Wrap wins over reset where both could apply (prev within WRAP_SLACK of the top AND v
    near zero): a rejoin landing in that 64-frame band would be read as a wrap. There is
    no DevAddr in InfluxDB to break the tie. Bounded, and stated rather than hidden.
    """
    if prev >= FCNT_MOD - WRAP_SLACK and (v - prev) % FCNT_MOD <= WRAP_SLACK:
        return "wrap"
    if v <= RESET_MAX:
        return "reset"
    raise UnexplainedDecrease(
        "f_cnt %d -> %d is neither a 16-bit wrap nor a session restart. A build must "
        "not guess: interleaved streams (the zero-EUI duplicate log, DEC-031, filtered "
        "in join.normalise_device_key) or a collector fault both look like this."
        % (prev, v))


def assign_sessions(rows, key=CANON_KEY, fcnt_key="fcnt", ts_key="_time", report=None):
    """Derive session_id from f_cnt_up resets. Adds session_id in place; returns rows.

    A device's FIRST observed frame opens a session by rule. Without that, a run of
    four episodes shows only three decreases and the opening attack-active window is
    silently demoted to attack-quiescent.

    A decrease opens a session ONLY if it is a restart near zero. A 16-bit wrap
    (65535 -> 0) continues the session and is marked fcnt_wrap_frame=1; before
    DEC-056 it opened one, and windows.py labelled an ordinary benign window
    benign-converging with no join and no ADR burst. Any other decrease RAISES.

    `report`, if a dict, receives {"wraps": [(dev, time, prev, v)], "resets": n}.
    """
    wraps, resets = [], 0
    by_dev = {}
    for r in rows:
        by_dev.setdefault(r[key], []).append(r)
    for dev, rs in by_dev.items():
        rs.sort(key=lambda r: r[ts_key])
        sid = 0
        prev = None
        for r in rs:
            v = int(r[fcnt_key])
            start, wrap = prev is None, False
            if prev is not None and v < prev:
                try:
                    kind = classify_decrease(prev, v)
                except UnexplainedDecrease as e:
                    raise UnexplainedDecrease("%s at %s: %s" % (dev, r[ts_key], e))
                if kind == "wrap":
                    wrap = True
                    wraps.append((dev, r[ts_key], prev, v))
                else:
                    start = True
                    resets += 1
            if start:
                sid += 1                      # first frame opens session 1
            r["session_id"] = "%s-s%d" % (dev, sid)
            r["session_start_frame"] = 1 if start else 0
            # DEC-060. A session opened BY RULE at the first observed frame is a real
            # start only if that frame restarts near zero. Otherwise the session was
            # already running when observation began -- left-censored, not a join.
            # Run 005 attack node: first frame f_cnt 1 (genuine). Run 004 fleet: first
            # frames ~45,000 (censored). Every decrease-opened session is genuine.
            r["session_start_genuine"] = 1 if (start and (prev is not None or v <= RESET_MAX)) else 0
            r["fcnt_wrap_frame"] = 1 if wrap else 0
            prev = v
    if isinstance(report, dict):
        report["wraps"] = wraps
        report["resets"] = resets
    return rows


def selftest_sessions():
    """Offline. Sequences are the measured shapes, device keys are placeholders."""
    t = [dt.datetime(2026, 9, 24, 3, 0, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=30 * i)
         for i in range(400)]
    fails = []

    def chk(name, got, exp):
        ok = got == exp
        print("  %-58s %-14r %s" % (name, got, "ok" if ok else "EXPECTED %r" % (exp,)))
        if not ok:
            fails.append(name)

    def run(seq, dev="dev-a"):
        rows = [{CANON_KEY: dev, "_time": t[i], "fcnt": v} for i, v in enumerate(seq)]
        rep = {}
        assign_sessions(rows, report=rep)
        return rows, rep

    # the three observed wraps, exactly as measured
    rows, rep = run([65533, 65534, 65535, 0, 1, 2])
    chk("observed wrap 65535->0: one session", len({r["session_id"] for r in rows}), 1)
    chk("observed wrap: marked on the 0 frame", [r["fcnt_wrap_frame"] for r in rows], [0, 0, 0, 1, 0, 0])
    chk("observed wrap: reported", len(rep["wraps"]), 1)
    # frames lost across the wrap
    rows, rep = run([65530, 65531, 3, 4])
    chk("wrap with frames lost: still one session", len({r["session_id"] for r in rows}), 1)
    # attack-node rejoins: 90 uplinks, restart at 1 (119 of 119 measured in Run 005)
    rows, rep = run(list(range(1, 91)) + list(range(1, 91)) + [1, 2])
    chk("Run 005 shape: three sessions", len({r["session_id"] for r in rows}), 3)
    chk("Run 005 shape: two resets, zero wraps", (rep["resets"], len(rep["wraps"])), (2, 0))
    # benign rejoin restarting at 0 (LILYGO / Heltec shape)
    rows, _ = run([45210, 45211, 0, 1])
    chk("benign rejoin at 0: two sessions", len({r["session_id"] for r in rows}), 2)
    # the first frame still opens a session
    rows, _ = run([500, 501])
    chk("first frame opens session 1", rows[0]["session_start_frame"], 1)
    chk("...but f_cnt 500 at first sight is LEFT-CENSORED, not a join", rows[0]["session_start_genuine"], 0)
    rows, _ = run([1, 2, 3])
    chk("first frame at f_cnt 1 is a genuine start", rows[0]["session_start_genuine"], 1)
    rows, _ = run([45210, 45211, 0, 1])
    chk("decrease-opened session is genuine", [r["session_start_genuine"] for r in rows], [0, 0, 1, 0])
    # unexplained decrease must raise, not guess
    try:
        run([49281, 43])
        chk("49281->43 raises (zero-EUI interleave shape)", "no raise", "raise")
    except UnexplainedDecrease:
        chk("49281->43 raises (zero-EUI interleave shape)", "raise", "raise")
    try:
        run([6378, 6091])
        chk("6378->6091 raises", "no raise", "raise")
    except UnexplainedDecrease:
        chk("6378->6091 raises", "raise", "raise")
    # a decrease from well below the top into near-zero is a reset, not a wrap
    rows, rep = run([30000, 1])
    chk("30000->1 is a reset", (rep["resets"], len(rep["wraps"])), (1, 0))
    # devices are independent
    ra, _ = run([65535, 0], dev="dev-a")
    rb, _ = run([90, 1], dev="dev-b")
    chk("per-device: wrap on a, reset on b",
        (len({r["session_id"] for r in ra}), len({r["session_id"] for r in rb})), (1, 2))
    print()
    print("SESSION SELFTEST %s" % ("FAIL: " + ", ".join(fails) if fails else "PASS"))
    return 1 if fails else 0


def session_boundaries(rows, key=CANON_KEY, ts_key="_time"):
    return [(r[key], r[ts_key], r["session_id"])
            for r in sorted(rows, key=lambda r: (r[key], r[ts_key]))
            if r.get("session_start_frame")]


# ------------------------------------------------------------------ live verification
RUN003 = ("2026-08-29T23:00:00Z", "2026-08-30T04:30:00Z", STM32_NODE2)


def verify():
    """Live reconciliation against Run 003. Every number here is independently
    recorded in the Run 003 note, so this checks the query layer against the vault
    rather than against itself."""
    start, stop, node2 = RUN003
    qa = query_api()
    fails = []

    def chk(name, got, exp):
        ok = got == exp
        print("  %-52s %-26s %s" % (name, repr(got), "ok" if ok else "EXPECTED %r" % (exp,)))
        if not ok:
            fails.append(name)

    ups = fetch_uplinks(qa, start, stop, node2)
    dls = fetch_downlinks(qa, start, stop, node2)
    ctl = fetch_adr_control(qa, start, stop, node2)
    dense = fetch_dense(qa, start, stop, node2)

    print("shape")
    chk("adr_uplink rows", len(ups), 560)
    chk("network_stats rows", len(dense), 560)
    chk("adr_downlink rows", len(dls), 20)
    chk("dense stream still keyed on device_eui", DENSE_KEY in dense[0], True)
    chk("dense stream NOT pre-renamed", CANON_KEY in dense[0], False)

    print("DEC-027 discriminant")
    chk("adr_ack_req==1 events", sum(int(u["adr_ack_req"]) for u in ups), 8)
    ka = [d for d in dls if int(d["ack"]) == 0 and int(d["fopts_len"]) in (0, 10)
          and int(d["mac_count"]) in (0, 2) and int(d["phy_len"]) in (12, 22)]
    bare = [d for d in ka if int(d["phy_len"]) == 12 and int(d["mac_count"]) == 0]
    full = [d for d in ka if int(d["phy_len"]) == 22 and int(d["linkadr_count"]) == 2]
    chk("bare keepalive answers (mech_b)", len(bare), 4)
    chk("full keepalive answers (honest)", len(full), 4)

    print("hazard 2 -- adr_control LinkADRReq collapse")
    rec = reconcile_linkadr(dls, ctl, strict=False)[node2]
    chk("expected from adr_downlink.linkadr_count", rec["expected"], 20)
    chk("stored in adr_control", rec["stored"], 16)
    chk("explained by multi-LinkADR collapse", rec["collapsed"], 4)
    chk("UNEXPLAINED residue", rec["residue"], 0)
    chk("every surviving Req is the operative block",
        {int(r["chmask"]) for r in ctl if r["cmd"] == "LinkADRReq"}, {65280})

    print("sessions")
    assign_sessions(ups)
    b = session_boundaries(ups)
    chk("sessions found (4 episodes, incl. the opening one)", len(b), 4)
    chk("distinct session_ids", len({u["session_id"] for u in ups}), 4)
    chk("uplinks per session", sorted(
        [sum(1 for u in ups if u["session_id"] == s)
         for s in {u["session_id"] for u in ups}]), [140, 140, 140, 140])

    print()
    if fails:
        print("VERIFY FAIL: %s" % ", ".join(fails))
        return 1
    print("VERIFY PASS -- query layer agrees with the Run 003 record on all counts")
    return 0


if __name__ == "__main__":
    if "--selftest-sessions" in sys.argv:
        sys.exit(selftest_sessions())
    if "--verify" in sys.argv:
        sys.exit(verify())
    print(__doc__)
