#!/usr/bin/env python3
"""Gateway TX duty cycle, DERIVED from the frozen exports (T-0130, DEC-067).

Methodology 3.8 / DEC-005 said gateway TX duty cycle was logged. It never was: no
gateway-side counter exists anywhere. This derives it from what IS recorded:

  adr_downlink  one record per data downlink the network server sent (sf, bw_hz,
                phy_len), so TX airtime = sum of LoRa time-on-air (features.lora_toa_ms,
                crc=False: LoRaWAN downlinks carry no payload CRC).

GATEWAY-WIDE, so every device the gateway transmitted to counts -- including devices
excluded from the dataset (they were still on air). The zero-EUI duplicate log
(DEC-031) is DROPPED: it re-records other devices' frames and would count them twice.

NOT RECORDED: join-accepts (every adr_downlink row is mtype 3, unconfirmed data down).
They are BOUNDED, not guessed: genuine session restarts (influx.classify_decrease ==
'reset') plus one opening session per device give the number of accepted joins; each
is charged the worst-case US915 join-accept -- 33 bytes (with CFList) at SF12 / 500 kHz
(RX2, DR8). Join-requests the server never answered cost the gateway nothing; answered
retries beyond one per session are NOT counted, and the sensitivity line says how many
would be needed to matter.

Reads through frozen._Export, so every file is sha256-checked against its MANIFEST.

    python3 tools/tx_duty.py [out.json]
"""
import collections, datetime as dt, hashlib, io, json, os, subprocess, sys
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "pipeline"))
import frozen, influx
from features import lora_toa_ms
from exclusions import ZERO_EUI

JA_WORST_MS = lora_toa_ms(12, 500000, 33, crc=False)


def run_stats(d):
    ex = frozen._Export(d)
    span = (ex.stop - ex.start).total_seconds()
    dl = ex._load("adr_downlink")
    frames, zero_rows = {}, 0
    for (tag, key), (_times, recs) in dl.items():
        if key == ZERO_EUI:
            zero_rows += len(recs)
            continue
        for (t, field, val, _c, _g) in recs:
            frames.setdefault((key, t), {})[field] = val
    bad = [k for k, v in frames.items() if not {"sf", "bw_hz", "phy_len", "mtype"} <= set(v)]
    if bad:
        raise SystemExit("downlink frames missing fields: %r" % bad[:3])
    mtypes = collections.Counter(int(v["mtype"]) for v in frames.values())
    per_hour, per_dev, toas = collections.Counter(), collections.Counter(), []
    for (dev, t), v in frames.items():
        a = lora_toa_ms(int(v["sf"]), int(v["bw_hz"]), int(v["phy_len"]), crc=False)
        toas.append(a)
        per_hour[t.replace(minute=0, second=0, microsecond=0)] += a
        per_dev[dev] += a
    up = ex._load("adr_uplink")
    resets, devices = 0, set()
    for (tag, key), (_times, recs) in up.items():
        if key == ZERO_EUI:
            continue
        devices.add(key)
        seq = [int(val) for (t, field, val, _c, _g) in recs if field == "fcnt"]
        for a, b in zip(seq, seq[1:]):
            if b < a:
                try:
                    resets += influx.classify_decrease(a, b) == "reset"
                except influx.UnexplainedDecrease:
                    pass
    joins = resets + len(devices)
    data_s = sum(toas) / 1000.0
    ja_s = joins * JA_WORST_MS / 1000.0
    full_hours = [h for h in per_hour if ex.start <= h and h + dt.timedelta(hours=1) <= ex.stop]
    worst_h = max(full_hours, key=lambda h: per_hour[h])
    return {
        "export": os.path.basename(d), "start": ex.start.isoformat(), "stop": ex.stop.isoformat(),
        "span_s": span, "data_downlinks": len(frames), "mtype_counts": dict(mtypes),
        "zero_eui_rows_dropped": zero_rows, "devices_transmitted_to": len(per_dev),
        "toa_ms_min": min(toas), "toa_ms_max": max(toas),
        "data_airtime_s": data_s, "data_duty_pct": 100 * data_s / span,
        "worst_full_hour": worst_h.isoformat(), "worst_hour_duty_pct": 100 * per_hour[worst_h] / 1000.0 / 3600,
        "join_accept_bound": {"session_restarts": resets, "opening_sessions": len(devices),
                              "joins_charged": joins, "worst_ms_each": JA_WORST_MS, "airtime_s": ja_s},
        "bounded_duty_pct": 100 * (data_s + ja_s) / span,
        "join_accepts_to_reach_1pct": int((0.01 * span - data_s) * 1000 / JA_WORST_MS),
    }


def main():
    head = subprocess.check_output(["git", "-C", REPO, "rev-parse", "HEAD"]).decode().strip()
    dirty = subprocess.check_output(["git", "-C", REPO, "status", "--porcelain"]).decode().strip()
    out = {"commit": head, "dirty": bool(dirty), "method": __doc__.strip().splitlines()[0],
           "runs": [run_stats(frozen.RUN004), run_stats(frozen.RUN005)]}
    for r in out["runs"]:
        b = r["join_accept_bound"]
        print("%s  %d data downlinks (%d zero-EUI rows dropped, %d devices)  airtime %.1f s / %.0f s"
              % (r["export"], r["data_downlinks"], r["zero_eui_rows_dropped"], r["devices_transmitted_to"],
                 r["data_airtime_s"], r["span_s"]))
        print("    data duty %.4f %%  worst full hour %.4f %% (%s)  ToA %.1f-%.1f ms"
              % (r["data_duty_pct"], r["worst_hour_duty_pct"], r["worst_full_hour"][:13], r["toa_ms_min"], r["toa_ms_max"]))
        print("    join-accept bound: %d restarts + %d opening = %d x %.1f ms = %.1f s  ->  bounded duty %.4f %%;"
              " %d join-accepts would be needed to reach 1 %%"
              % (b["session_restarts"], b["opening_sessions"], b["joins_charged"], b["worst_ms_each"],
                 b["airtime_s"], r["bounded_duty_pct"], r["join_accepts_to_reach_1pct"]))
    if len(sys.argv) > 1:
        io.open(sys.argv[1], "w").write(json.dumps(out, indent=1) + "\n")
        print("wrote %s  sha256 %s" % (sys.argv[1], hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest()))


if __name__ == "__main__":
    main()
