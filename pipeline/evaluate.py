#!/usr/bin/env python3
"""Phase 3 evaluation harness (DEC-056; Tracker T-0128 step 5).

Three one-class models x three feature families x DR ablations, on the 60 admitted
Run 005 pairs and the strict 57 (DEC-055), over the pre-registered folds (folds.py),
plus the Run-004-only reference condition. Reads the FROZEN exports only.

THE ORDER OF OPERATIONS IS THE POINT
------------------------------------
Every setting that can move a result is in PREREG below. `--run` REFUSES until
PREREG_RATIFIED names the Decision Log entry that ratified it, so no setting can be
chosen after an outcome has been seen. `--smoke` exercises the whole pipeline on fold 0
and prints shapes, timings and finiteness only -- it computes NO metric against a label.

    python3 evaluate.py --smoke
    python3 evaluate.py --run          # only once PREREG_RATIFIED is set

UNIT OF INFERENCE
-----------------
The pair (DEC-027). Every honest arm is scored exactly once, by the fold model that did
not train on it (DEC-056). Metrics pool out-of-fold scores; confidence intervals resample
PAIRS; algorithm comparisons are paired across pairs.
"""
import argparse
import datetime as dt
import hashlib
import io
import json
import math
import os
import pickle
import random
import subprocess
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import folds          # noqa: E402
import frozen         # noqa: E402
import roster         # noqa: E402
import windows        # noqa: E402

# =============================================================================
# PRE-REGISTRATION -- ratify before --run. Changing anything here after a run
# is a new, recorded decision, never a quiet edit.
# =============================================================================
PREREG_RATIFIED = "DEC-063"     # ratified by Shawn 2026-09-29, as proposed in e73d694

SEED = 20260929                 # same seed as the fold table

PREREG = {
    "window_secs": 900,                                           # DEC-037
    "feature_sets": [                                             # DEC-056, DEC-058
        ("metadata", "none"), ("metadata", "dr"), ("metadata", "dr+indirect"),
        ("control", "none"), ("control", "dr"),
        ("joint", "none"), ("joint", "dr"), ("joint", "dr+indirect"),
    ],
    "models": {
        "iforest": "IsolationForest(n_estimators=100, contamination=0.05, "
                   "random_state=SEED); unscaled; score = -score_samples",
        "ocsvm": "StandardScaler -> OneClassSVM(kernel=rbf, nu=0.05, gamma=auto); "
                 "score = -decision_function",
        "autoencoder": "StandardScaler -> Dense(h=max(2, ceil(n/2)), relu) -> "
                       "Dense(n, linear); Adam(1e-3); MSE; batch 64; <= 200 epochs; "
                       "EarlyStopping(val_loss, patience 10, restore best); val = 20% "
                       "seeded holdout of the training rows; threshold = 95th "
                       "percentile of val reconstruction error; score = reconstruction MSE",
    },
    # None -> value. Rule: the NEUTRAL value, never a value that is itself an attack
    # signature, with the Feature Spec 2.3 sentinel carrying presence. 0 is wrong for the
    # ack bits: datarate_ack = 0 IS the Mechanism B NACK.
    "impute": {
        "datarate_ack_min": 1, "chmask_ack_min": 1, "power_ack_min": 1,   # adr_exchange_present
        "dl_bare_at_adrackreq": 0,                                         # dl_present
        "dl_fopts_len": 0, "dl_mac_count": 0, "dl_linkadr_count": 0,       # dl_present
        "txpower_final": 0, "commanded_dr": 0, "dr_gap": 0,                # adr_exchange_present
    },
    "must_not_be_none": ["actual_dr", "meta_iat_mean_s", "meta_iat_sd_s", "meta_rssi_var"],
    "headlines": {
        "session":   ("attack-active", "benign-converging"),   # DEC-027 headline 1
        "sustained": ("attack-keepalive", "benign-keepalive"),  # DEC-027 headline 2
        "quiescent": ("attack-quiescent", "benign-silent"),     # DEC-026 honesty problem
    },
    "prevalence_curves": [0.5, 0.10, 0.01],                     # DEC-017
    "bootstrap": {"resamples": 2000, "unit": "pair", "ci": 0.95},
    "model_comparison": "exact McNemar on per-pair correctness at the operating point "
                        "(attack window flagged AND paired honest window not flagged); "
                        "Holm across the 3 model pairs within each family x ablation x "
                        "condition x headline",
    "supplementary_fpr": "FPR on the Run 005 concurrent admitted fleet (benign windows no "
                         "model trained on), per model x feature set, fold-0 model",
    "latency": "fold-0 joint/none models; 1000 single-window predictions on DEB1, "
               "perf_counter; mean and p95 ms; plus mean window-build ms",
}

RUN004 = ("2026-08-30T21:15:00Z", "2026-09-06T21:15:00Z")
RUN005 = ("2026-09-24T21:06:00Z", "2026-09-28T16:14:19Z")
GT005 = os.path.join(frozen.RUN005, "groundtruth__run-20260924T211059Z.jsonl")
ADMITTED = ["HELTEC_1", "HELTEC_2", "LILYGO_1", "LILYGO_2", "RAK4631_NODE2", "STM32_NODE1"]
OUT_ROOT = os.path.expanduser("~/thesis-data/phase3")


class HarnessError(RuntimeError):
    pass


# ----------------------------------------------------------------- dataset
def assemble(qa, with_fleet005=True):
    """Baseline (Run 004 fleet), paired episodes (Run 005 attack node), optional
    held-out fleet (Run 005 concurrent). Rows are tagged; nothing else is changed."""
    t0 = time.perf_counter()
    base, brep = windows.build_baseline(qa, RUN004[0], RUN004[1],
                                        [getattr(roster, n) for n in ADMITTED],
                                        PREREG["window_secs"])
    t_base = time.perf_counter() - t0
    for r in base:
        r["_src"] = "run004"
    ep, erep = windows.build(qa, RUN005[0], RUN005[1], PREREG["window_secs"],
                             roster.STM32_NODE2, GT005, None, admit_exclusions=("E-015",))
    table = folds.load(check=True)
    by_ep = {}
    for p in table["pairs"]:
        by_ep[p["honest_episode"]] = (p["pair"], "honest", p["fold"], p["strict57"])
        by_ep[p["attack_episode"]] = (p["pair"], "attack", p["fold"], p["strict57"])
    for r in ep:
        pair, arm, fold, s57 = by_ep[r["episode"]]
        if (arm == "attack") != bool(r["defy"]):
            raise HarnessError("episode %s: fold table says %s, measured defy %s"
                               % (r["episode"], arm, r["defy"]))
        r.update(_src="run005", _pair=pair, _arm=arm, _fold=fold, _strict57=s57)
    fleet = []
    if with_fleet005:
        fleet, _ = windows.build_baseline(qa, RUN005[0], RUN005[1],
                                          [getattr(roster, n) for n in ADMITTED],
                                          PREREG["window_secs"])
        for r in fleet:
            r["_src"] = "run005-fleet"
    for r in base + ep + fleet:
        if not r["e006_clean"]:
            raise HarnessError("E-006 unclean window reached assembly")
    info = {"baseline_windows": len(base), "episode_windows": len(ep),
            "fleet005_windows": len(fleet),
            "baseline_build_ms_per_window": 1000.0 * t_base / max(len(base), 1),
            "episode_lost_frames": erep["groundtruth"]["lost_frames"],
            "folds_sha256": _sha_file(folds.TABLE)}
    return base, ep, fleet, info


def encode(rows, family, ablation):
    ab_dr = ablation in ("dr", "dr+indirect")
    ab_ind = ablation == "dr+indirect"
    m, info = windows.model_matrix(rows, ablate_dr=ab_dr, family=family, ablate_indirect=ab_ind)
    cols = list(m[0].keys()) if m else []
    X = np.empty((len(m), len(cols)), dtype=np.float64)
    for i, r in enumerate(m):
        for j, c in enumerate(cols):
            v = r[c]
            if v is None:
                if c in PREREG["must_not_be_none"] or c not in PREREG["impute"]:
                    raise HarnessError("feature %s is None and has no pre-registered "
                                       "imputation -- refusing to guess" % c)
                v = PREREG["impute"][c]
            X[i, j] = float(v)
    if not np.isfinite(X).all():
        raise HarnessError("non-finite value in %s/%s" % (family, ablation))
    return X, cols


def dataset_sha(base, ep, fleet):
    keep = sorted(set(windows.MODEL_FEATURES) | {"stratum", "defy", "w_index"})
    canon = []
    for r in base + ep + fleet:
        canon.append([r.get("_src"), r.get("dev_eui"), r.get("session_id"), r.get("w_index")]
                     + [r.get(k) for k in keep])
    return hashlib.sha256(json.dumps(canon, default=str).encode("utf-8")).hexdigest()


# ----------------------------------------------------------------- models
def _seed_all():
    random.seed(SEED)
    np.random.seed(SEED)


def fit_model(name, Xtr):
    from sklearn.preprocessing import StandardScaler
    _seed_all()
    if name == "iforest":
        from sklearn.ensemble import IsolationForest
        m = IsolationForest(n_estimators=100, contamination=0.05, random_state=SEED).fit(Xtr)
        return {"name": name, "model": m}
    if name == "ocsvm":
        from sklearn.svm import OneClassSVM
        sc = StandardScaler().fit(Xtr)
        m = OneClassSVM(kernel="rbf", nu=0.05, gamma="auto").fit(sc.transform(Xtr))
        return {"name": name, "model": m, "scaler": sc}
    if name == "autoencoder":
        os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
        import tensorflow as tf
        import keras
        keras.backend.clear_session()
        keras.utils.set_random_seed(SEED)
        tf.config.experimental.enable_op_determinism()
        rng = np.random.RandomState(SEED)
        idx = rng.permutation(len(Xtr))
        n_val = max(1, int(round(0.2 * len(Xtr))))
        val_i, tr_i = idx[:n_val], idx[n_val:]
        sc = StandardScaler().fit(Xtr[tr_i])
        A, V = sc.transform(Xtr[tr_i]), sc.transform(Xtr[val_i])
        n = Xtr.shape[1]
        h = max(2, int(math.ceil(n / 2.0)))
        net = keras.Sequential([keras.Input((n,)), keras.layers.Dense(h, activation="relu"),
                                keras.layers.Dense(n, activation="linear")])
        net.compile(optimizer=keras.optimizers.Adam(1e-3), loss="mse")
        net.fit(A, A, validation_data=(V, V), epochs=200, batch_size=64, verbose=0,
                shuffle=True, callbacks=[keras.callbacks.EarlyStopping(
                    monitor="val_loss", patience=10, restore_best_weights=True)])
        err = np.mean((np.asarray(net(V, training=False)) - V) ** 2, axis=1)
        return {"name": name, "model": net, "scaler": sc,
                "threshold": float(np.percentile(err, 95)), "hidden": h,
                "val_rows": int(n_val)}
    raise HarnessError("unknown model %s" % name)


def score(fm, X):
    """(anomaly_score, flagged). Higher score = more anomalous, for every model."""
    if fm["name"] == "iforest":
        return -fm["model"].score_samples(X), fm["model"].predict(X) == -1
    if fm["name"] == "ocsvm":
        Z = fm["scaler"].transform(X)
        return -fm["model"].decision_function(Z), fm["model"].predict(Z) == -1
    Z = fm["scaler"].transform(X)
    # Direct call, not predict(): predict() carries ~tens of ms of per-call overhead that
    # would swamp a single-window latency measurement. Numerically identical.
    err = np.mean((np.asarray(fm["model"](Z, training=False)) - Z) ** 2, axis=1)
    return err, err > fm["threshold"]


# ----------------------------------------------------------------- splits
def split(base, ep, fold, strict57):
    """fold=None is the Run-004-only reference: train on the baseline, test all pairs."""
    pool = [r for r in ep if r["_strict57"] or not strict57]
    if fold is None:
        return base, pool
    train = base + [r for r in pool if r["_arm"] == "honest" and r["_fold"] != fold]
    test = [r for r in pool if r["_fold"] == fold]
    if {id(r) for r in train} & {id(r) for r in test}:
        raise HarnessError("a window is in both train and test")
    return train, test


def run_cell(name, family, ablation, base, ep, strict57):
    """Out-of-fold scores for every Run 005 window, plus the reference condition."""
    out = []
    for fold in list(range(folds.N_FOLDS)) + [None]:
        train, test = split(base, ep, fold, strict57)
        Xtr, cols = encode(train, family, ablation)
        Xte, _ = encode(test, family, ablation)
        fm = fit_model(name, Xtr)
        s, f = score(fm, Xte)
        for r, si, fi in zip(test, s, f):
            out.append({"model": name, "family": family, "ablation": ablation,
                        "condition": "strict57" if strict57 else "admitted60",
                        "scheme": "reference" if fold is None else "cv",
                        "fold": fold, "pair": r["_pair"], "arm": r["_arm"],
                        "stratum": r["stratum"], "w_index": r["w_index"],
                        "score": float(si), "flag": bool(fi)})
    return out, cols


# ----------------------------------------------------------------- metrics
def _auc(pos, neg):
    """Mann-Whitney ROC-AUC, ties 0.5."""
    if not pos or not neg:
        return None
    allv = sorted([(v, 1) for v in pos] + [(v, 0) for v in neg])
    ranks, i = {}, 0
    rank_sum = 0.0
    vals = [v for v, _ in allv]
    while i < len(allv):
        j = i
        while j < len(allv) and vals[j] == vals[i]:
            j += 1
        r = (i + j + 1) / 2.0
        rank_sum += r * sum(1 for k in range(i, j) if allv[k][1] == 1)
        i = j
    n1, n0 = len(pos), len(neg)
    return (rank_sum - n1 * (n1 + 1) / 2.0) / (n1 * n0)


def _ap(pos, neg):
    from sklearn.metrics import average_precision_score
    y = [1] * len(pos) + [0] * len(neg)
    return float(average_precision_score(y, list(pos) + list(neg)))


def headline_metrics(rows, pos_stratum, neg_stratum, rng):
    P = {r["pair"]: r for r in rows if r["stratum"] == pos_stratum}
    N = {r["pair"]: r for r in rows if r["stratum"] == neg_stratum}
    pairs = sorted(set(P) & set(N))
    if len(pairs) != len(P) or len(pairs) != len(N):
        raise HarnessError("headline %s/%s is not paired one-to-one" % (pos_stratum, neg_stratum))
    tp = sum(P[p]["flag"] for p in pairs)
    fp = sum(N[p]["flag"] for p in pairs)
    n = len(pairs)
    tpr, fpr = tp / float(n), fp / float(n)
    prec = tp / float(tp + fp) if tp + fp else None
    f1 = 2 * tp / float(2 * tp + fp + (n - tp)) if n else None
    m = {"pairs": n, "tp": tp, "fn": n - tp, "fp": fp, "tn": n - fp,
         "recall": tpr, "fpr": fpr, "precision_balanced": prec, "f1": f1,
         "roc_auc": _auc([P[p]["score"] for p in pairs], [N[p]["score"] for p in pairs]),
         "pr_auc": _ap([P[p]["score"] for p in pairs], [N[p]["score"] for p in pairs]),
         "paired_win_rate": sum(1.0 if P[p]["score"] > N[p]["score"] else
                                0.5 if P[p]["score"] == N[p]["score"] else 0.0
                                for p in pairs) / n,
         "precision_at_prevalence": {}}
    for pi in PREREG["prevalence_curves"]:
        d = tpr * pi + fpr * (1 - pi)
        m["precision_at_prevalence"][str(pi)] = (tpr * pi / d) if d else None
    boots_auc, boots_f1 = [], []
    for _ in range(PREREG["bootstrap"]["resamples"]):
        bs = [pairs[rng.randint(0, n - 1)] for _ in range(n)]
        boots_auc.append(_auc([P[p]["score"] for p in bs], [N[p]["score"] for p in bs]))
        btp = sum(P[p]["flag"] for p in bs)
        bfp = sum(N[p]["flag"] for p in bs)
        boots_f1.append(2 * btp / float(2 * btp + bfp + (n - btp)) if n else None)
    lo, hi = 2.5, 97.5
    m["roc_auc_ci95"] = [float(np.percentile(boots_auc, lo)), float(np.percentile(boots_auc, hi))]
    m["f1_ci95"] = [float(np.percentile(boots_f1, lo)), float(np.percentile(boots_f1, hi))]
    m["_correct"] = dict((p, bool(P[p]["flag"]) and not bool(N[p]["flag"])) for p in pairs)
    return m


def mcnemar_exact(a, b):
    """Two-sided exact McNemar on paired booleans (dict pair -> bool)."""
    from scipy.stats import binomtest
    n01 = sum(1 for p in a if a[p] and not b[p])
    n10 = sum(1 for p in a if b[p] and not a[p])
    n = n01 + n10
    return {"a_only": n01, "b_only": n10,
            "p": 1.0 if n == 0 else float(binomtest(n01, n, 0.5).pvalue)}


def holm(ps):
    order = sorted(range(len(ps)), key=lambda i: ps[i])
    adj, run = [None] * len(ps), 0.0
    for k, i in enumerate(order):
        run = max(run, min(1.0, (len(ps) - k) * ps[i]))
        adj[i] = run
    return adj


# ----------------------------------------------------------------- provenance
def _sha_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def provenance():
    repo = os.path.dirname(HERE)
    head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"]).decode().strip()
    dirty = subprocess.check_output(["git", "-C", repo, "status", "--porcelain",
                                     "--untracked-files=no"]).decode().strip()
    return {"commit": head, "dirty": bool(dirty),
            "requirements_sha256": _sha_file(os.path.join(repo, "requirements.txt")),
            "exports": {os.path.basename(d): _sha_file(os.path.join(d, "MANIFEST.json"))
                        for d in (frozen.RUN004, frozen.RUN005)},
            "prereg_sha256": hashlib.sha256(json.dumps(PREREG, sort_keys=True).encode()).hexdigest(),
            "prereg_ratified": PREREG_RATIFIED, "seed": SEED}


# ----------------------------------------------------------------- modes
def smoke():
    """Whole pipeline, fold 0, admitted-60. Prints NO metric computed against a label."""
    print("SMOKE -- shapes, timings, finiteness only. No label-based metric is computed.")
    qa = frozen.FrozenQuery()
    base, ep, fleet, info = assemble(qa)
    print("  assembled: baseline %d, episodes %d, fleet005 %d; build %.2f ms/window"
          % (info["baseline_windows"], info["episode_windows"], info["fleet005_windows"],
             info["baseline_build_ms_per_window"]))
    print("  dataset sha256 %s" % dataset_sha(base, ep, fleet)[:16])
    train, test = split(base, ep, 0, False)
    print("  fold 0: train %d (baseline %d + honest %d), test %d"
          % (len(train), len(base), len(train) - len(base), len(test)))
    rtrain, rtest = split(base, ep, None, True)
    print("  reference strict57: train %d, test %d" % (len(rtrain), len(rtest)))
    for fam, ab in PREREG["feature_sets"]:
        Xtr, cols = encode(train, fam, ab)
        Xte, _ = encode(test, fam, ab)
        Xfl, _ = encode(fleet, fam, ab)
        for name in PREREG["models"]:
            t0 = time.perf_counter()
            fm = fit_model(name, Xtr)
            fit_s = time.perf_counter() - t0
            s, f = score(fm, Xte)
            sf, ff = score(fm, Xfl)
            ok = np.isfinite(s).all() and np.isfinite(sf).all() and len(s) == len(test)
            print("  %-8s %-11s %-11s cols %2d  fit %6.2fs  scores finite %s"
                  % (fam, ab, name, len(cols), fit_s, ok))
            if not ok:
                raise HarnessError("non-finite scores")
    print("SMOKE PASS")
    return 0


def full_run():
    if not PREREG_RATIFIED:
        raise SystemExit("REFUSING: PREREG is not ratified. Record the ratification in the "
                         "Decision Log and set PREREG_RATIFIED to its DEC- id first.")
    prov = provenance()
    if prov["dirty"]:
        raise SystemExit("REFUSING: working tree is dirty; results must map to a commit.")
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = os.path.join(OUT_ROOT, "%s-%s" % (stamp, prov["commit"][:7]))
    os.makedirs(out_dir)
    qa = frozen.FrozenQuery()
    base, ep, fleet, info = assemble(qa)
    prov["dataset_sha256"] = dataset_sha(base, ep, fleet)
    prov["assembly"] = info
    all_scores, results = [], []
    rng = random.Random(SEED)
    for strict in (False, True):
        for fam, ab in PREREG["feature_sets"]:
            per_model = {}
            for name in PREREG["models"]:
                t0 = time.perf_counter()
                sc, cols = run_cell(name, fam, ab, base, ep, strict)
                all_scores.extend(sc)
                for scheme in ("cv", "reference"):
                    rows = [x for x in sc if x["scheme"] == scheme]
                    res = {"model": name, "family": fam, "ablation": ab,
                           "condition": "strict57" if strict else "admitted60",
                           "scheme": scheme, "features": cols,
                           "wall_s": round(time.perf_counter() - t0, 2), "headlines": {}}
                    for h, (ps, ns) in PREREG["headlines"].items():
                        res["headlines"][h] = headline_metrics(rows, ps, ns, rng)
                    res["all_windows"] = {"roc_auc": _auc(
                        [x["score"] for x in rows if x["arm"] == "attack"],
                        [x["score"] for x in rows if x["arm"] == "honest"])}
                    results.append(res)
                    if scheme == "cv":
                        per_model[name] = res
                print("  %-10s %-8s %-11s %-11s done" % ("strict57" if strict else "admitted60",
                                                          fam, ab, name))
            names = sorted(per_model)
            for h in PREREG["headlines"]:
                comps = [(a, b) for i, a in enumerate(names) for b in names[i + 1:]]
                tests = [mcnemar_exact(per_model[a]["headlines"][h]["_correct"],
                                       per_model[b]["headlines"][h]["_correct"]) for a, b in comps]
                adj = holm([t["p"] for t in tests])
                for (a, b), t, pa in zip(comps, tests, adj):
                    t.update(a=a, b=b, p_holm=pa)
                results.append({"comparison": h, "family": fam, "ablation": ab,
                                "condition": "strict57" if strict else "admitted60",
                                "tests": tests})
    # supplementary: unseen benign fleet, fold-0 models, admitted60
    supp = []
    train0, _ = split(base, ep, 0, False)
    for fam, ab in PREREG["feature_sets"]:
        Xtr, _ = encode(train0, fam, ab)
        Xfl, _ = encode(fleet, fam, ab)
        for name in PREREG["models"]:
            _, f = score(fit_model(name, Xtr), Xfl)
            supp.append({"model": name, "family": fam, "ablation": ab,
                         "fleet_windows": int(len(f)), "fpr": float(np.mean(f))})
    # latency: fold-0 joint/none
    lat = []
    Xtr, _ = encode(train0, "joint", "none")
    _, test0 = split(base, ep, 0, False)
    Xte, _ = encode(test0, "joint", "none")
    import psutil
    for name in PREREG["models"]:
        rss0 = psutil.Process().memory_info().rss
        fm = fit_model(name, Xtr)
        rss1 = psutil.Process().memory_info().rss
        ts = []
        for i in range(1000):
            x = Xte[i % len(Xte):i % len(Xte) + 1]
            t0 = time.perf_counter()
            score(fm, x)
            ts.append(1000.0 * (time.perf_counter() - t0))
        lat.append({"model": name, "mean_ms": float(np.mean(ts)), "p95_ms": float(np.percentile(ts, 95)),
                    "fit_rss_delta_mb": (rss1 - rss0) / 1e6,
                    "model_bytes": len(pickle.dumps(fm["model"])) if name != "autoencoder" else None})
    for r in results:
        for h in r.get("headlines", {}).values():
            h.pop("_correct", None)
    json.dump({"provenance": prov, "prereg": PREREG, "results": results,
               "supplementary_fleet_fpr": supp, "latency": lat},
              io.open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8"),
              indent=1, default=str)
    import csv
    import gzip
    with gzip.open(os.path.join(out_dir, "window_scores.csv.gz"), "wt", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_scores[0].keys()))
        w.writeheader()
        w.writerows(all_scores)
    with io.open(os.path.join(out_dir, "SHA256SUMS"), "w", encoding="utf-8") as fh:
        for n in ("results.json", "window_scores.csv.gz"):
            fh.write("%s  %s\n" % (_sha_file(os.path.join(out_dir, n)), n))
    print("RESULTS %s" % out_dir)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--print-prereg", action="store_true")
    a = ap.parse_args()
    if a.print_prereg:
        print(json.dumps(PREREG, indent=1))
    elif a.smoke:
        sys.exit(smoke())
    elif a.run:
        sys.exit(full_run())
    else:
        print(__doc__)
