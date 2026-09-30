#!$HOME/thesis-env/bin/python
"""Build the offline portability-benchmark bundle (Pi 4-class, Analysis Plan deliverable).

Runs on DEB1. Produces a directory that bench.py can run on ANY host with no InfluxDB,
no network and no real DevEUI:

  data/Xtr.npy, data/Xte.npy, data/cols.json   fold-0 joint/none, admitted-60 (DEC-063 latency cell)
  models/<m>.pkl (+ autoencoder.keras)          fitted on DEB1 by evaluate.fit_model
  data/scores_deb1.npz                          DEB1 scores of those models on Xte
  export-pseudo/                                HELTEC_1, whole of Run 004, re-keyed to the
                                                roster.sample.py placeholder; MANIFEST-checked
  code/                                         git archive HEAD:pipeline + tools/pi4_bench,
                                                roster.sample.py installed as roster.py
  BUNDLE.json, SHA256SUMS

Guards (refuses to write a bundle that fails any):
  1. dataset sha256 reproduces the DEC-063 run's (ebe5d4be...).
  2. the bundle's DEB1-fitted scores reproduce the ratified run's fold-0 joint/none
     admitted-60 cv scores from window_scores.csv.gz (the stored results, not a re-derivation).
  3. the pseudonymised export yields the SAME window feature rows as the real export
     (bench.py compares its window feature hash against the one written here).
"""
import csv, gzip, hashlib, importlib.util, io, json, os, pickle, shutil, subprocess, sys, tarfile
REPO = os.path.expanduser("~/lorawan-thesis-testbed")
sys.path.insert(0, os.path.join(REPO, "pipeline"))
import numpy as np
import evaluate, frozen, roster, windows

RUN_DIR = os.path.expanduser("~/thesis-data/phase3/20260929T230858Z-db2461b")
DATASET_SHA_PREFIX = "ebe5d4bebce76808"
OUT = os.path.expanduser(sys.argv[1] if len(sys.argv) > 1 else "~/thesis-data/phase3/pi4-bench-bundle")


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def feature_hash(rows):
    keep = sorted(set(windows.MODEL_FEATURES) | {"stratum", "defy", "w_index"})
    return hashlib.sha256(json.dumps([[r.get(k) for k in keep] for r in rows],
                                     default=str).encode()).hexdigest()


if os.path.exists(OUT):
    sys.exit("REFUSING: %s exists" % OUT)
head = subprocess.check_output(["git", "-C", REPO, "rev-parse", "HEAD"]).decode().strip()
dirty = subprocess.check_output(["git", "-C", REPO, "status", "--porcelain"]).decode().strip()
if dirty:
    sys.exit("REFUSING: working tree dirty -- bundle must map to a commit")
for d in ("data", "models", "export-pseudo", "code"):
    os.makedirs(os.path.join(OUT, d))

# ---- 1. dataset, fold-0 joint/none
qa = frozen.FrozenQuery()
base, ep, fleet, info = evaluate.assemble(qa)
dsha = evaluate.dataset_sha(base, ep, fleet)
if not dsha.startswith(DATASET_SHA_PREFIX):
    sys.exit("FAIL: dataset sha %s != DEC-063 run %s..." % (dsha, DATASET_SHA_PREFIX))
train0, test0 = evaluate.split(base, ep, 0, False)
Xtr, cols = evaluate.encode(train0, "joint", "none")
Xte, _ = evaluate.encode(test0, "joint", "none")
np.save(os.path.join(OUT, "data", "Xtr.npy"), Xtr)
np.save(os.path.join(OUT, "data", "Xte.npy"), Xte)
json.dump(cols, io.open(os.path.join(OUT, "data", "cols.json"), "w"))
print("fold 0 joint/none: Xtr %s  Xte %s  dataset %s" % (Xtr.shape, Xte.shape, dsha[:16]))

# ---- 2. fit on DEB1, save, and check against the stored run
stored = {}
with gzip.open(os.path.join(RUN_DIR, "window_scores.csv.gz"), "rt", newline="") as f:
    for r in csv.DictReader(f):
        if (r["family"], r["ablation"], r["condition"], r["scheme"], r["fold"]) == \
                ("joint", "none", "admitted60", "cv", "0"):
            stored.setdefault(r["model"], []).append(float(r["score"]))
scores = {}
for name in evaluate.PREREG["models"]:
    fm = evaluate.fit_model(name, Xtr)
    s, fl = evaluate.score(fm, Xte)
    ref = np.asarray(stored[name])
    d = float(np.max(np.abs(s - ref)))
    tol = 1e-9 * max(1.0, float(np.max(np.abs(ref))))
    print("  %-11s vs stored run: n %d/%d  max|diff| %.3g  %s"
          % (name, len(s), len(ref), d, "OK" if len(s) == len(ref) and d <= tol else "FAIL"))
    if len(s) != len(ref) or d > tol:
        sys.exit("FAIL: bundle model does not reproduce the ratified run's scores")
    scores[name] = s
    scores[name + "_flag"] = fl
    if name == "autoencoder":
        fm["model"].save(os.path.join(OUT, "models", "autoencoder.keras"))
        side = {k: v for k, v in fm.items() if k != "model"}
        pickle.dump(side, open(os.path.join(OUT, "models", "autoencoder.pkl"), "wb"))
    else:
        pickle.dump(fm, open(os.path.join(OUT, "models", name + ".pkl"), "wb"))
np.savez(os.path.join(OUT, "data", "scores_deb1.npz"), **scores)

# ---- 3. pseudonymised single-device export (HELTEC_1, whole Run 004)
spec = importlib.util.spec_from_file_location("roster_sample", os.path.join(REPO, "pipeline", "roster.sample.py"))
rs = importlib.util.module_from_spec(spec); spec.loader.exec_module(rs)
REAL, PSEUDO = roster.HELTEC_1, rs.HELTEC_1
src = frozen.RUN004
man = json.load(io.open(os.path.join(src, "MANIFEST.json")))
gw_map = {}
pman = {"run": "004-pseudo-HELTEC_1", "start": man["start"], "stop": man["stop"],
        "note": "Pseudonymised benchmark slice: HELTEC_1 only, DevEUI -> roster.sample "
                "placeholder, gateway_id -> gw-pN, device_name dropped. Built by "
                "tools/pi4_bench/make_bundle.py at %s from %s" % (head[:7], os.path.basename(src)),
        "files": []}
KEEP = ["_field", "_measurement", "_time", "_value", "cmd", "dev_eui", "device_eui", "gateway_id"]
for fe in man["files"]:
    if fe["bucket"] != "lorawan-metrics":
        continue
    p = os.path.join(src, fe["file"])
    rows = []
    with gzip.open(p, "rt", newline="", encoding="utf-8") as f:
        rd = csv.DictReader(f)
        for r in rd:
            if r.get("dev_eui") != REAL and r.get("device_eui") != REAL:
                continue
            for k in ("dev_eui", "device_eui"):
                if r.get(k):
                    r[k] = PSEUDO
            if r.get("gateway_id"):
                r["gateway_id"] = gw_map.setdefault(r["gateway_id"], "gw-p%d" % len(gw_map))
            rows.append(r)
        fields = [k for k in KEEP if k in rd.fieldnames]
    blob = "\n".join(json.dumps(r, sort_keys=True) for r in rows)
    if REAL in blob:
        sys.exit("FAIL: real DevEUI survives in %s" % fe["file"])
    out = os.path.join(OUT, "export-pseudo", fe["file"])
    with gzip.open(out, "wt", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore"); w.writeheader()
        for r in rows:
            w.writerow(r)
    pman["files"].append({"file": fe["file"], "bucket": fe["bucket"], "measurement": fe["measurement"],
                          "rows": len(rows), "bytes": os.path.getsize(out), "sha256": sha(out)})
    print("  pseudo %-40s %7d rows" % (fe["file"], len(rows)))
io.open(os.path.join(OUT, "export-pseudo", "MANIFEST.json"), "w").write(json.dumps(pman, indent=2) + "\n")

# real-export reference windows for the same device and span
wr, _ = windows.build_baseline(frozen.FrozenQuery(src), man["start"], man["stop"], [REAL], 900)
real_hash = feature_hash(wr)
print("  real-export HELTEC_1 windows %d  feature hash %s" % (len(wr), real_hash[:16]))

# ---- 4. code: committed tree only, sample roster as roster.py
tar = os.path.join(OUT, "code.tar")
subprocess.check_call(["git", "-C", REPO, "archive", "-o", tar, "HEAD", "pipeline", "tools/pi4_bench"])
with tarfile.open(tar) as t:
    t.extractall(os.path.join(OUT, "code"), filter="data")
os.remove(tar)
pd = os.path.join(OUT, "code", "pipeline")
if os.path.exists(os.path.join(pd, "roster.py")):
    sys.exit("FAIL: a roster.py is committed")
shutil.copy2(os.path.join(pd, "roster.sample.py"), os.path.join(pd, "roster.py"))
for root, _, files in os.walk(OUT):
    for fn in files:
        if fn.endswith((".py", ".json", ".csv", ".txt")) and REAL in io.open(os.path.join(root, fn), errors="ignore").read():
            sys.exit("FAIL: real DevEUI found in %s" % os.path.join(root, fn))

bundle = {"commit": head, "dataset_sha256": dsha, "source_run": os.path.basename(RUN_DIR),
          "cell": "fold 0, joint/none, admitted60", "Xtr": list(Xtr.shape), "Xte": list(Xte.shape),
          "features": cols, "pseudo_export": {"device": "HELTEC_1", "span": [man["start"], man["stop"]],
                                              "real_windows": len(wr), "real_feature_hash": real_hash},
          "deb1_scores_reproduce_stored_run": True}
io.open(os.path.join(OUT, "BUNDLE.json"), "w").write(json.dumps(bundle, indent=1) + "\n")
lines = []
for root, _, files in os.walk(OUT):
    for fn in sorted(files):
        p = os.path.join(root, fn)
        if "__pycache__" in p or fn == "SHA256SUMS":
            continue
        lines.append("%s  %s\n" % (sha(p), os.path.relpath(p, OUT)))
io.open(os.path.join(OUT, "SHA256SUMS"), "w").write("".join(sorted(lines, key=lambda l: l[66:])))
print("BUNDLE OK  %s  (%d files)" % (OUT, len(lines)))
