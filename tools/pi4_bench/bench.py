#!/usr/bin/env python3
"""Offline portability benchmark (Analysis Plan deliverable; Pi 4-class).

Run from an extracted bundle made by make_bundle.py, with the bundle's own code:

    <venv>/bin/python <bundle>/code/tools/pi4_bench/bench.py <bundle> <out.json>

Identical on every host, so DEB1 and the Pi are compared like for like. Measures:
  host        model, cores, RAM, OS, library versions, governor, throttle/temp before+after
  equivalence DEB1-fitted models scored here vs DEB1's own scores (portability of the
              fitted artefacts: same numbers, same flags?)
  latency     DEC-063 protocol unchanged: 1000 single-window score() calls per model,
              cycling Xte, no warm-up, mean and p95 (plus p50 and first-call)
  windows     build_baseline() over the pseudonymised HELTEC_1 Run 004 export,
              ms/window, and a feature hash that must equal the real-export hash
  refit       fit_model() here on the same Xtr: wall time, and agreement of the
              on-device model's scores/flags with DEB1's
  memory      peak RSS (ru_maxrss) after each phase
No label-based metric is computed; nothing here can move a Phase 3 result.
"""
import hashlib, io, json, os, pickle, platform, resource, subprocess, sys, time
BUNDLE = os.path.abspath(sys.argv[1])
OUTP = sys.argv[2]
sys.path.insert(0, os.path.join(BUNDLE, "code", "pipeline"))
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
import numpy as np
import evaluate, frozen, roster, windows


def rss_mb():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def sh(cmd):
    try:
        return subprocess.check_output(cmd, shell=True, stderr=subprocess.DEVNULL, timeout=10).decode().strip()
    except Exception:
        return None


def health():
    t = sh("cat /sys/class/thermal/thermal_zone0/temp")
    return {"throttled": sh("vcgencmd get_throttled"),
            "temp_c": float(t) / 1000 if t and t.isdigit() else None,
            "freq_mhz": [int(x) // 1000 for x in (sh("cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq") or "").split()],
            "loadavg": os.getloadavg()}


def host():
    import sklearn, scipy, tensorflow, keras, psutil
    model = sh("tr -d '\\0' </proc/device-tree/model") or sh("grep -m1 'model name' /proc/cpuinfo | cut -d: -f2")
    return {"hostname": platform.node(), "model": model, "machine": platform.machine(),
            "cores": os.cpu_count(), "ram_mb": psutil.virtual_memory().total // 2**20,
            "os": sh(". /etc/os-release; echo $PRETTY_NAME"), "kernel": platform.release(),
            "python": platform.python_version(),
            "governor": sh("cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"),
            "max_freq_mhz": int(sh("cat /sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq") or 0) // 1000,
            "versions": {"numpy": np.__version__, "scikit-learn": sklearn.__version__,
                         "scipy": scipy.__version__, "tensorflow": tensorflow.__version__,
                         "keras": keras.__version__, "psutil": psutil.__version__}}


def load_models():
    import keras
    out = {}
    for name in evaluate.PREREG["models"]:
        if name == "autoencoder":
            fm = pickle.load(open(os.path.join(BUNDLE, "models", "autoencoder.pkl"), "rb"))
            fm["model"] = keras.models.load_model(os.path.join(BUNDLE, "models", "autoencoder.keras"))
        else:
            fm = pickle.load(open(os.path.join(BUNDLE, "models", name + ".pkl"), "rb"))
        out[name] = fm
    return out


def agree(s, f, ref_s, ref_f):
    from scipy.stats import spearmanr
    return {"max_abs_diff": float(np.max(np.abs(s - ref_s))),
            "max_rel_diff": float(np.max(np.abs(s - ref_s) / np.maximum(np.abs(ref_s), 1e-12))),
            "flags_differ": int(np.sum(f != ref_f)), "n": int(len(s)),
            "spearman": float(spearmanr(s, ref_s)[0])}


R = {"host": host(), "health_before": health(), "bundle": json.load(io.open(os.path.join(BUNDLE, "BUNDLE.json")))}
Xtr = np.load(os.path.join(BUNDLE, "data", "Xtr.npy"))
Xte = np.load(os.path.join(BUNDLE, "data", "Xte.npy"))
ref = np.load(os.path.join(BUNDLE, "data", "scores_deb1.npz"))
t0 = time.perf_counter()
models = load_models()
R["model_load_s"] = time.perf_counter() - t0
R["rss_after_load_mb"] = rss_mb()

R["equivalence"] = {}
for name, fm in models.items():
    s, f = evaluate.score(fm, Xte)
    R["equivalence"][name] = agree(s, f, ref[name], ref[name + "_flag"])

R["latency"] = []
for name, fm in models.items():
    ts = []
    for i in range(1000):
        x = Xte[i % len(Xte):i % len(Xte) + 1]
        t0 = time.perf_counter()
        evaluate.score(fm, x)
        ts.append(1000.0 * (time.perf_counter() - t0))
    R["latency"].append({"model": name, "mean_ms": float(np.mean(ts)), "p50_ms": float(np.median(ts)),
                         "p95_ms": float(np.percentile(ts, 95)), "first_ms": ts[0],
                         "max_ms": float(np.max(ts))})
R["rss_after_latency_mb"] = rss_mb()

pd = os.path.join(BUNDLE, "export-pseudo")
t0 = time.perf_counter()
qa = frozen.FrozenQuery(pd)
t_open = time.perf_counter() - t0
m = qa.exports[0].manifest
t0 = time.perf_counter()
rows, rep = windows.build_baseline(qa, m["start"], m["stop"], [roster.HELTEC_1], 900)
t_build = time.perf_counter() - t0
keep = sorted(set(windows.MODEL_FEATURES) | {"stratum", "defy", "w_index"})
fh = hashlib.sha256(json.dumps([[r.get(k) for k in keep] for r in rows], default=str).encode()).hexdigest()
R["windows"] = {"device": "HELTEC_1 (pseudonymised)", "windows": len(rows),
                "uplinks": rep["devices"][roster.HELTEC_1]["uplinks"],
                "open_verify_s": t_open, "build_s": t_build,
                "ms_per_window": 1000.0 * t_build / max(len(rows), 1),
                "feature_hash": fh, "matches_real_export": fh == R["bundle"]["pseudo_export"]["real_feature_hash"]}
R["rss_after_windows_mb"] = rss_mb()

R["refit"] = {}
for name in evaluate.PREREG["models"]:
    t0 = time.perf_counter()
    fm = evaluate.fit_model(name, Xtr)
    fit_s = time.perf_counter() - t0
    s, f = evaluate.score(fm, Xte)
    R["refit"][name] = dict(fit_s=fit_s, **agree(s, f, ref[name], ref[name + "_flag"]))
    if name == "autoencoder":
        R["refit"][name]["threshold_here"] = fm["threshold"]
        R["refit"][name]["threshold_deb1"] = models[name]["threshold"]
R["rss_peak_mb"] = rss_mb()
R["health_after"] = health()
io.open(OUTP, "w").write(json.dumps(R, indent=1, default=str) + "\n")

print("host      %s  %s  py%s" % (R["host"]["model"], R["host"]["os"], R["host"]["python"]))
print("health    before %s %.1fC  after %s %.1fC" % (R["health_before"]["throttled"], R["health_before"]["temp_c"] or 0,
                                                     R["health_after"]["throttled"], R["health_after"]["temp_c"] or 0))
for n, e in R["equivalence"].items():
    print("equiv     %-11s max|d| %.3g  flags differ %d/%d" % (n, e["max_abs_diff"], e["flags_differ"], e["n"]))
for l in R["latency"]:
    print("latency   %-11s mean %7.3f ms  p95 %7.3f ms  first %7.1f ms" % (l["model"], l["mean_ms"], l["p95_ms"], l["first_ms"]))
w = R["windows"]
print("windows   %d windows  %.2f ms/window  (open+verify %.2fs)  hash match %s" % (w["windows"], w["ms_per_window"], w["open_verify_s"], w["matches_real_export"]))
for n, e in R["refit"].items():
    print("refit     %-11s fit %7.2fs  max|d| %.3g  flags differ %d  rho %.6f" % (n, e["fit_s"], e["max_abs_diff"], e["flags_differ"], e["spearman"]))
print("peak RSS  %.0f MB" % R["rss_peak_mb"])
