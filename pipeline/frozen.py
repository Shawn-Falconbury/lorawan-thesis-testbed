#!/usr/bin/env python3
"""Frozen-export data source: the pipeline reads the exported runs, not live InfluxDB.

DEC-056: every Phase 3 figure is computed from the checksummed exports under
~/thesis-data/<run>/, never from the live database. Live InfluxDB keeps accepting
writes, can be reconfigured, and its contents for a window are not pinned by anything a
reader can check. An export is pinned by its MANIFEST sha set.

HOW IT PLUGS IN
---------------
FrozenQuery stands where an influxdb_client query_api would. influx._raw() hands off to
its frozen_raw(), which returns records of the IDENTICAL shape -- so _regroup(), its
field-set assertions, the join guard, reconcile_linkadr() and everything downstream run
unchanged. There is exactly one new code path, and it is below every existing guard.

THREE GUARDS OF ITS OWN
-----------------------
1. Every file is sha256-checked against MANIFEST.json on open. A modified export is
   refused, not read.
2. A query that is not wholly inside one export's [start, stop) RAISES. An export
   returns nothing for times it does not cover, and nothing is indistinguishable from a
   converged fleet emitting nothing -- the absence-as-no-information failure (DEC-006,
   DEC-026, DEC-029, DEC-031) in a new place.
3. A measurement absent from the manifest raises rather than returning empty.

    python3 frozen.py --parity      # live vs frozen, row-for-row
"""
import bisect
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import os

EXPORT_ROOT = os.path.expanduser("~/thesis-data")
RUN004 = os.path.join(EXPORT_ROOT, "2026-08-30-run-004")
RUN005 = os.path.join(EXPORT_ROOT, "2026-09-28-run-005")


class FrozenError(RuntimeError):
    pass


def _t(x):
    if isinstance(x, dt.datetime):
        if x.tzinfo is None:
            raise FrozenError("naive datetime %r -- refusing to guess a timezone" % x)
        return x.astimezone(dt.timezone.utc)
    return dt.datetime.fromisoformat(x.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def _num(v):
    try:
        return int(v)
    except ValueError:
        return float(v)


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class _Export(object):
    def __init__(self, d):
        self.dir = d
        self.manifest = json.load(io.open(os.path.join(d, "MANIFEST.json"), encoding="utf-8"))
        self.start = _t(self.manifest["start"])
        self.stop = _t(self.manifest["stop"])
        self.files = {}
        for f in self.manifest["files"]:
            p = os.path.join(d, f["file"])
            if _sha(p) != f["sha256"]:
                raise FrozenError("%s: sha256 does not match MANIFEST -- refusing" % p)
            self.files[f["measurement"]] = (p, f["rows"])
        self._cache = {}

    def covers(self, start, stop):
        return self.start <= start and stop <= self.stop

    def _load(self, measurement):
        if measurement in self._cache:
            return self._cache[measurement]
        if measurement not in self.files:
            raise FrozenError("%s has no %s export" % (self.dir, measurement))
        path, want = self.files[measurement]
        by_key = {}
        n = 0
        with gzip.open(path, "rt", newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                n += 1
                rec = (_t(r["_time"]), r["_field"], _num(r["_value"]),
                       r.get("cmd") or None, r.get("gateway_id") or None)
                for tag in ("dev_eui", "device_eui"):
                    if r.get(tag):
                        by_key.setdefault((tag, r[tag]), []).append(rec)
        if n != want:
            raise FrozenError("%s: read %d records, MANIFEST says %d" % (path, n, want))
        idx = {}
        for k, recs in by_key.items():
            recs.sort(key=lambda x: x[0])
            idx[k] = ([x[0] for x in recs], recs)
        self._cache[measurement] = idx
        return idx

    def raw(self, measurement, start, stop, key, dev_eui):
        idx = self._load(measurement)
        keys = [k for k in idx if k[0] == key and (dev_eui is None or k[1] == dev_eui)]
        out = []
        for k in keys:
            times, recs = idx[k]
            lo = bisect.bisect_left(times, start)
            hi = bisect.bisect_left(times, stop)
            for (t, field, val, cmd, gw) in recs[lo:hi]:
                out.append({"_time": t, "_field": field, "_value": val,
                            "key": k[1], "cmd": cmd, "gateway_id": gw})
        return out


class FrozenQuery(object):
    """Pass wherever the pipeline takes `qa`. Holds one or more exports."""

    def __init__(self, *dirs):
        if not dirs:
            dirs = (RUN004, RUN005)
        self.exports = [_Export(d) for d in dirs]

    def frozen_raw(self, measurement, start, stop, key, dev_eui=None):
        s, e = _t(start), _t(stop)
        hit = [x for x in self.exports if x.covers(s, e)]
        if len(hit) != 1:
            raise FrozenError(
                "query %s..%s is not wholly inside exactly one export (%s). An export "
                "returns nothing outside its bounds, and nothing looks like a quiet fleet."
                % (s.isoformat(), e.isoformat(),
                   ", ".join("%s [%s, %s)" % (os.path.basename(x.dir), x.start.isoformat(),
                                                x.stop.isoformat()) for x in self.exports)))
        return hit[0].raw(measurement, s, e, key, dev_eui)

    def query(self, *a, **k):
        raise FrozenError("FrozenQuery does not run Flux. Route through influx._raw().")


def parity(slices=None):
    """Live InfluxDB vs frozen export, every fetcher, row-for-row."""
    import influx
    import roster
    live = influx.query_api()
    fz = FrozenQuery()
    if slices is None:
        slices = [
            ("Run 005 attack node, whole run", "2026-09-24T21:06:00Z", "2026-09-28T16:14:19Z",
             roster.STM32_NODE2),
            ("Run 005 RAK4631-Node2, 12 h", "2026-09-25T00:00:00Z", "2026-09-25T12:00:00Z",
             roster.RAK4631_NODE2),
            ("Run 004 HELTEC-V3-Node1, 12 h", "2026-09-01T00:00:00Z", "2026-09-01T12:00:00Z",
             roster.HELTEC_1),
            ("Run 004 LILYGO-2, 12 h", "2026-09-03T06:00:00Z", "2026-09-03T18:00:00Z",
             roster.LILYGO_2),
        ]
    fails = 0
    for name, s, e, dev in slices:
        print(name)
        for fn in ("fetch_uplinks", "fetch_downlinks", "fetch_adr_control", "fetch_dense"):
            a = getattr(influx, fn)(live, s, e, dev)
            b = getattr(influx, fn)(fz, s, e, dev)
            ok = a == b
            fails += not ok
            note = ""
            if not ok:
                diff = [(x, y) for x, y in zip(a, b) if x != y][:1]
                note = "  first diff: %r" % (diff,)
            print("  %-18s live %6d  frozen %6d  %s%s" % (fn, len(a), len(b),
                                                       "identical" if ok else "DIFFER", note))
    try:
        fz.frozen_raw("adr_uplink", "2026-09-06T20:00:00Z", "2026-09-07T01:00:00Z",
                      "dev_eui", None)
        print("  out-of-bounds query did NOT raise"); fails += 1
    except FrozenError:
        print("  out-of-bounds query raises: ok")
    print("\nPARITY %s" % ("FAIL (%d)" % fails if fails else "PASS"))
    return 1 if fails else 0


if __name__ == "__main__":
    import sys
    if "--parity" in sys.argv:
        sys.exit(parity())
    print(__doc__)
