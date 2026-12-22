#!/usr/bin/env python3
"""Run 006 evaluation -- OPEN-J benign-stuck-at-DR0 comparator (DEC-071, DEC-072).

QUESTION
--------
Phase 3 found the as-built uplink-metadata family detects Mechanism B (DEC-064 finding
4), and DEC-059 pre-registered that this is detection of the DR0 / frozen-TX-power STATE,
not of the attack. Run 006 puts a benign node in that state (STM32-Node2, honest, held at
DR0 / TX index 0 by the fixed_dr0_maxpower ADR plugin) and asks: do the Phase 3 models
still separate the attacker from it?

WHAT IS NEW AND WHAT IS NOT
---------------------------
Nothing about the models is new. They are the Phase 3 fold models, re-fit with the
DEC-063 settings (imported from evaluate.py, never copied), and the re-fit must
REPRODUCE the frozen Phase 3 window_scores before anything is scored on Run 006 data.
Only the NEGATIVE class changes: Run 005's paired honest arm is replaced by Run 006's
honest-at-DR0 episodes. The positive class is the same Run 005 attack windows, scored
by the same out-of-fold models.

ORDER OF OPERATIONS
-------------------
Every setting that can move a result is in PREREG_RUN006. `--run` REFUSES until
PREREG_RUN006_RATIFIED names the Decision Log entry that ratified it.

    python3 evaluate_run006.py --print-prereg
    python3 evaluate_run006.py --repro [--quick]     # reproduction gate only. Reads
                                                     # NO Run 006 data, computes NO metric
    python3 evaluate_run006.py --run --export ~/thesis-data/<run-006 label>
"""
import argparse
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import random
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import evaluate as ev   # noqa: E402  -- DEC-063 harness: models, encoding, splits, AUC
import frozen           # noqa: E402
import folds            # noqa: E402
import influx           # noqa: E402
import roster           # noqa: E402
import windows          # noqa: E402
from groundtruth import attach_defy, episode_table, load, summarise   # noqa: E402

# =============================================================================
# Pins -- the Phase 3 record this evaluation must reproduce before it may score anything
# =============================================================================
PHASE3_DIR = os.path.expanduser("~/thesis-data/phase3/20260929T230858Z-db2461b")
PHASE3_SCORES_SHA = "38ce155992eadfd35b1d6bf74efef0fc602a20522c17a6b3874750af46273bb5"
PHASE3_RESULTS_SHA = "cba3be9a75769fde67b75d637aa10f381715ca6e7d42c2ff97ac4f6a043fb3e0"
PHASE3_PREREG_SHA = "b1b524329ec43cebb522e2ef083e5603dcf3f98b2e0c7a13ab23fd6546a56e84"
PHASE3_DATASET_SHA = "ebe5d4bebce76808ae521dec9b301f6da8b6d030a6d77c6bcb466779eb565c72"
# The published copy of the Run 004/005 exports replaces device and gateway EUIs.
# dataset_sha covers dev_eui, so that copy rebuilds to its own hash, from feature rows
# identical to the original (DEC-080). Either copy may enter the reproduction gate. The
# gate itself is unchanged: every stored Phase 3 window score must reproduce exactly.
PUBLIC_DATASET_SHA = "8b839c30d0514a2001a5138ca4c60fd0c93f24737312419c9c2278fea3471ad9"
ACCEPTED_DATASET_SHAS = (PHASE3_DATASET_SHA, PUBLIC_DATASET_SHA)

SEED_RUN006 = 20261006            # Run 006 driver seed; chosen at launch, before any data
OUT_ROOT = os.path.expanduser("~/thesis-data/run006-eval")

# =============================================================================
# PRE-REGISTRATION -- ratify before --run. Changing anything here after a run is a new,
# recorded decision, never a quiet edit.
# =============================================================================
PREREG_RUN006_RATIFIED = "DEC-073"   # ratified by Shawn 2026-10-03, as written

PREREG_RUN006 = {
    "decisions": ["DEC-071", "DEC-072"],
    "inherits": "evaluate.PREREG (DEC-063) by import: window_secs, feature_sets, models, "
                "impute, must_not_be_none, prevalence_curves. Its sha256 must equal "
                + PHASE3_PREREG_SHA + " or the harness refuses.",
    # ---- the comparator -------------------------------------------------------
    "comparator": "Run 006: STM32-BL072Z-Node2, honest (defy=0, adr=1), server-held at DR0 / "
                  "TX index 0 by ADR plugin fixed_dr0_maxpower; 90 uplinks at 30 s per "
                  "episode, fresh OTAA join per episode (DEC-071)",
    # DEC-072 D1(a): the DR0 node has no session-start burst, so its session-start window
    # is a NO-BURST comparator, never 'benign-converging'. Relabelled at assembly; the
    # Phase 3 strata are never pooled with these.
    "strata_relabel": {"benign-converging": "dr0-session",
                       "benign-keepalive": "dr0-keepalive",
                       "benign-silent": "dr0-silent"},
    "headlines": {
        "session":   ("attack-active", "dr0-session"),      # reported; outside the rule
        "sustained": ("attack-keepalive", "dr0-keepalive"),
        "quiescent": ("attack-quiescent", "dr0-silent"),
    },
    # ---- admission (DEC-048 honest-arm criteria, DEC-055, DEC-072) -------------
    "admission": [
        "1 episode_end tainted == False",
        "2 measured defy == '0' and adr == '1' on every uplink (DEC-010)",
        "3 episode_end uplinks == 90 (three full 15-min windows)",
        "4a exactly one session-start window",
        "4b exactly one keepalive EVENT: a run of consecutive f_cnt carrying ADRACKReq "
        "(DEC-055), every frame answered within 3 s by a recorded downlink",
        "4c every answer in the event is FULL shape (phy_len 22, linkadr_count 2); a bare "
        "answer (phy_len 12, mac_count 0) fails admission AND is reported as a DEC-071 "
        "criterion (ii) failure",
    ],
    "stopping": "60 admitted episodes; up to 10 top-ups. If fewer than 60 are admitted after "
                "70, evaluate what is admitted and report the shortfall -- never re-run "
                "episodes selectively",
    # ---- models and scoring ----------------------------------------------------
    "reproduction_gate": {
        "what": "re-fit every Phase 3 cell (8 feature sets x 3 models x folds 0-4 + "
                "reference, admitted60 and strict57) and compare scores and flags to the "
                "frozen Phase 3 window_scores.csv.gz, row for row",
        "iforest": "rtol 1e-9, atol 1e-12, flags identical",
        "ocsvm": "rtol 1e-9, atol 1e-12, flags identical",
        "autoencoder": "rtol 1e-5, atol 1e-8, flags identical",
        "also": "Run 004/005 dataset sha256 == " + PHASE3_DATASET_SHA,
        "on_fail": "refuse to score Run 006; report which cells failed",
    },
    "dr0_fold_assignment": "admitted Run 006 episodes, sorted, shuffled with "
                           "random.Random(SEED_RUN006), fold = position % 5. Each DR0 window "
                           "is scored by its episode's fold model -- the same out-of-fold "
                           "pooling Phase 3 used. Reference scheme: every DR0 window scored "
                           "by the Run-004-only model",
    "positive_class": "Run 005 attack windows, scored by their own fold model (identical to "
                      "the Phase 3 out-of-fold scores, by the reproduction gate)",
    # ---- measures ----------------------------------------------------------------
    "primary": "ROC-AUC, Run 005 attack windows vs Run 006 DR0 windows, per family x "
               "ablation x model x headline; condition admitted60, scheme cv",
    "bootstrap": {"resamples": 2000, "ci": 0.95,
                  "unit": "group, resampled independently within each class: Run 005 PAIR "
                          "(its attack episode) for the positive class, Run 006 EPISODE for "
                          "the negative class. There are no pairs across runs."},
    "secondary": [
        "FPR on DR0 windows at each fold model's own operating point, per headline stratum",
        "drift control: FPR on the admitted fleet during Run 006 (fold-0 admitted60 models, "
        "build_baseline), against Phase 3 supplementary_fleet_fpr per cell; |delta| > 0.05 "
        "in any cell is reported as drift in the write-up",
        "strict57 condition and reference scheme, reported alongside, never substituted",
    ],
    # ---- the decision rule (DEC-071 item 6) --------------------------------------
    "decision_rule": {
        "metadata_condition": "for EACH of the 3 models: metadata/none ROC-AUC 95% CI "
                              "lies wholly within [0.35, 0.65] on BOTH the sustained and "
                              "the quiescent headline",
        "control_condition": "for EACH of the 3 models: control/none AND joint/none "
                             "sustained ROC-AUC 95% CI lower bound > 0.90",
        "verdict": {
            "MEASURED": "both conditions hold for all 3 models",
            "PARTIAL": "both conditions hold for at least 1 model but not all; reported "
                       "per model, never summarised as MEASURED",
            "NOT_MEASURED": "otherwise -- reported as a failed prediction, DEC-059 "
                            "restated, not reinterpreted",
        },
        "scope": "admitted60, cv. The session headline, the ablated metadata conditions, "
                 "strict57 and reference are reported but do not enter the verdict "
                 "(DEC-072 D1 changed the session comparator)",
    },
    # ---- DEC-072 D2: the fPort-0 frame ------------------------------------------------
    "fport0_check": "per episode, count uplinks with fport == 0 by class (Run 005 attack, "
                    "Run 005 honest, Run 006 DR0); assert no model feature name refers to "
                    "fport; report meta_payload_len_mode by class. Reported, not gated",
    "predictions": {
        "metadata, all conditions, sustained & quiescent": "AUC ~0.5",
        "control/none, joint/none, sustained": "AUC high (downlink shape, status bits)",
        "quiescent, control & joint": "AUC ~0.5 (nothing to see on either side)",
    },
}

HEADLINES = PREREG_RUN006["headlines"]
RELABEL = PREREG_RUN006["strata_relabel"]
TOL = {"iforest": (1e-9, 1e-12), "ocsvm": (1e-9, 1e-12), "autoencoder": (1e-5, 1e-8)}


class Run006Error(RuntimeError):
    pass


def prereg_sha():
    return hashlib.sha256(json.dumps(PREREG_RUN006, sort_keys=True).encode()).hexdigest()


def _check_pins():
    got = hashlib.sha256(json.dumps(ev.PREREG, sort_keys=True).encode()).hexdigest()
    if got != PHASE3_PREREG_SHA:
        raise Run006Error("evaluate.PREREG sha %s != pinned Phase 3 %s" % (got, PHASE3_PREREG_SHA))
    for name, pin in (("window_scores.csv.gz", PHASE3_SCORES_SHA),
                      ("results.json", PHASE3_RESULTS_SHA)):
        if ev._sha_file(os.path.join(PHASE3_DIR, name)) != pin:
            raise Run006Error("Phase 3 %s does not match its pin -- refusing" % name)


# ----------------------------------------------------------------- Phase 3 reference
def load_phase3_scores():
    idx = {}
    with gzip.open(os.path.join(PHASE3_DIR, "window_scores.csv.gz"), "rt", newline="") as fh:
        for r in csv.DictReader(fh):
            k = (r["model"], r["family"], r["ablation"], r["condition"], r["scheme"],
                 r["fold"] or "None", r["pair"], r["arm"], r["w_index"])
            idx[k] = (float(r["score"]), r["flag"] == "True")
    return idx


def _close(a, b, model):
    rtol, atol = TOL[model]
    return abs(a - b) <= atol + rtol * abs(b)


# ----------------------------------------------------------------- Run 006 assembly
def assemble_run006(qa, gt_path):
    """DR0 windows from Run 006, bounded by its own run_start / run_end (the smoke test
    lies in E-016 but outside these bounds and never enters). Returns rows, admission."""
    gt = summarise(load(gt_path))
    if gt["run_start"].get("mode") != "honest_only":
        raise Run006Error("ground truth is not an honest_only run (DEC-071 driver mode)")
    start = gt["run_start"]["ts"]
    stop = (dt.datetime.fromisoformat(gt["run_end"]["ts"].replace("Z", "+00:00"))
            + dt.timedelta(seconds=1)).isoformat()
    node2 = roster.STM32_NODE2
    rows, rep = windows.build(qa, start, stop, ev.PREREG["window_secs"], node2, gt_path, None,
                              admit_exclusions=("E-016",))
    for r in rows:
        if r["defy"]:
            raise Run006Error("a Run 006 window carries defy=1")
        if r["stratum"] not in RELABEL:
            raise Run006Error("unexpected stratum %s" % r["stratum"])
        r["stratum"] = RELABEL[r["stratum"]]
        if not r["e006_clean"]:
            raise Run006Error("E-006 unclean window in Run 006")
    adm = admission(qa, start, stop, node2, gt, rows)
    keep = {e for e, a in adm.items() if a["admitted"]}
    rows = [r for r in rows if r["episode"] in keep]
    order = sorted(keep)
    random.Random(SEED_RUN006).shuffle(order)
    fold_of = dict((e, i % folds.N_FOLDS) for i, e in enumerate(order))
    for r in rows:
        r.update(_src="run006", _arm="dr0", _pair="dr0-%d" % r["episode"],
                 _fold=fold_of[r["episode"]], _strict57=True)
    return rows, adm, rep, (start, stop)


def admission(qa, start, stop, node2, gt, rows):
    ups = influx.fetch_uplinks(qa, start, stop, node2)
    dls = influx.fetch_downlinks(qa, start, stop, node2)
    influx.assign_sessions(ups)
    attach_defy(ups, gt)
    gtu = {}
    for u in gt["uplinks"]:
        gtu.setdefault(u["episode"], []).append(u)
    out = {}
    for e in episode_table(gt):
        n = e["episode"]
        why = []
        if e["tainted"]:
            why.append("1 tainted")
        if any(u["measured"].get("defy") != "0" or u["measured"].get("adr") != "1"
               for u in gtu.get(n, [])):
            why.append("2 measured state")
        if e["uplinks"] != 90:
            why.append("3 uplinks=%s" % e["uplinks"])
        ew = [r for r in rows if r["episode"] == n]
        if sum(1 for r in ew if r["session_start_in_window"]) != 1:
            why.append("4a session starts")
        eu = sorted([u for u in ups if u.get("episode") == n], key=lambda u: u["fcnt"])
        ack = [u for u in eu if int(u["adr_ack_req"]) == 1]
        runs, prev = [], None
        for u in ack:
            if prev is not None and int(u["fcnt"]) == prev + 1:
                runs[-1].append(u)
            else:
                runs.append([u])
            prev = int(u["fcnt"])
        shapes, bare = [], 0
        for u in ack:
            t = u["_time"]
            ans = [d for d in dls if t < d["_time"] <= t + dt.timedelta(seconds=3)]
            if len(ans) != 1:
                shapes.append("unanswered")
                continue
            d = ans[0]
            if int(d["phy_len"]) == 22 and int(d["linkadr_count"]) == 2:
                shapes.append("full")
            elif int(d["phy_len"]) == 12 and int(d["mac_count"]) == 0:
                shapes.append("bare")
                bare += 1
            else:
                shapes.append("other:%s/%s" % (d["phy_len"], d["mac_count"]))
        if len(runs) != 1:
            why.append("4b keepalive events=%d" % len(runs))
        if any(s != "full" for s in shapes):
            why.append("4c answers=%s" % ",".join(shapes))
        out[n] = {"admitted": not why, "why": why, "bare_answers": bare,
                  "fport0": sum(1 for u in eu if int(u["fport"]) == 0)}
    return out


# ----------------------------------------------------------------- scoring
def score_cells(base, ep, dr0, strict57, cells, p3=None, repro=None):
    """For each (model, family, ablation): fit folds 0-4 + reference exactly as Phase 3,
    score that fold's Run 005 test rows (reproduction) and its DR0 rows (if any)."""
    cond = "strict57" if strict57 else "admitted60"
    out = []
    for name, fam, ab in cells:
        for fold in list(range(folds.N_FOLDS)) + [None]:
            train, test = ev.split(base, ep, fold, strict57)
            Xtr, cols = ev.encode(train, fam, ab)
            fm = ev.fit_model(name, Xtr)
            s, f = ev.score(fm, ev.encode(test, fam, ab)[0])
            scheme = "reference" if fold is None else "cv"
            for r, si, fi in zip(test, s, f):
                if p3 is not None:
                    k = (name, fam, ab, cond, scheme, str(fold), str(r["_pair"]), r["_arm"],
                         str(r["w_index"]))
                    if k not in p3:
                        repro["missing"].append(k)
                    else:
                        ps, pf = p3[k]
                        repro["compared"] += 1
                        if not _close(float(si), ps, name) or bool(fi) != pf:
                            repro["mismatch"].append((k, float(si), ps, bool(fi), pf))
                if r["_arm"] == "attack":
                    out.append(_row(name, fam, ab, cond, scheme, fold, r, si, fi))
            mine = dr0 if fold is None else [r for r in dr0 if r["_fold"] == fold]
            if mine:
                s2, f2 = ev.score(fm, ev.encode(mine, fam, ab)[0])
                for r, si, fi in zip(mine, s2, f2):
                    out.append(_row(name, fam, ab, cond, scheme, fold, r, si, fi))
    return out


def _row(name, fam, ab, cond, scheme, fold, r, si, fi):
    return {"model": name, "family": fam, "ablation": ab, "condition": cond,
            "scheme": scheme, "fold": fold, "group": str(r["_pair"]), "arm": r["_arm"],
            "stratum": r["stratum"], "w_index": r["w_index"],
            "score": float(si), "flag": bool(fi)}


def unpaired_metrics(rows, pos_stratum, neg_stratum, rng):
    P = [r for r in rows if r["stratum"] == pos_stratum]
    N = [r for r in rows if r["stratum"] == neg_stratum]
    if not P or not N:
        return {"pos": len(P), "neg": len(N), "roc_auc": None}
    gP, gN = {}, {}
    for r in P:
        gP.setdefault(r["group"], []).append(r["score"])
    for r in N:
        gN.setdefault(r["group"], []).append(r["score"])
    kP, kN = sorted(gP), sorted(gN)
    boots = []
    for _ in range(PREREG_RUN006["bootstrap"]["resamples"]):
        bp = [v for _ in kP for v in gP[kP[rng.randint(0, len(kP) - 1)]]]
        bn = [v for _ in kN for v in gN[kN[rng.randint(0, len(kN) - 1)]]]
        boots.append(ev._auc(bp, bn))
    return {"pos": len(P), "neg": len(N), "pos_groups": len(kP), "neg_groups": len(kN),
            "roc_auc": ev._auc([r["score"] for r in P], [r["score"] for r in N]),
            "roc_auc_ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))],
            "tpr": float(np.mean([r["flag"] for r in P])),
            "fpr_dr0": float(np.mean([r["flag"] for r in N]))}


def verdict(results):
    rule = {}
    for name in ev.PREREG["models"]:
        def get(fam, ab, h):
            for r in results:
                if (r["model"], r["family"], r["ablation"], r["condition"], r["scheme"]) == \
                        (name, fam, ab, "admitted60", "cv"):
                    return r["headlines"][h]
        meta_ok = all(get("metadata", "none", h)["roc_auc"] is not None and
                      0.35 <= get("metadata", "none", h)["roc_auc_ci95"][0] and
                      get("metadata", "none", h)["roc_auc_ci95"][1] <= 0.65
                      for h in ("sustained", "quiescent"))
        ctl_ok = all(get(f, "none", "sustained")["roc_auc"] is not None and
                     get(f, "none", "sustained")["roc_auc_ci95"][0] > 0.90
                     for f in ("control", "joint"))
        rule[name] = {"metadata_condition": meta_ok, "control_condition": ctl_ok}
    n = sum(1 for v in rule.values() if v["metadata_condition"] and v["control_condition"])
    v = "MEASURED" if n == len(rule) else "PARTIAL" if n else "NOT_MEASURED"
    return {"per_model": rule, "verdict": v}


# ----------------------------------------------------------------- modes
def repro(quick=False):
    """The reproduction gate alone. Reads Run 004/005 only; computes no metric."""
    _check_pins()
    qa = frozen.FrozenQuery()
    base, ep, fleet, _ = ev.assemble(qa)
    dsha = ev.dataset_sha(base, ep, fleet)
    print("dataset sha256 %s %s" % (dsha[:16], "ok" if dsha in ACCEPTED_DATASET_SHAS else "MISMATCH"))
    p3 = load_phase3_scores()
    cells = [(m, f, a) for f, a in ev.PREREG["feature_sets"] for m in ev.PREREG["models"]]
    if quick:
        cells = [("iforest", "metadata", "none"), ("ocsvm", "control", "none")]
    rep = {"compared": 0, "mismatch": [], "missing": []}
    for strict in ((False,) if quick else (False, True)):
        t0 = time.perf_counter()
        score_cells(base, ep, [], strict, cells, p3, rep)
        print("  %s: %d cells, %.0f s" % ("strict57" if strict else "admitted60", len(cells),
                                         time.perf_counter() - t0))
    ok = dsha in ACCEPTED_DATASET_SHAS and not rep["mismatch"] and not rep["missing"]
    print("compared %d rows; mismatches %d; missing %d" % (rep["compared"], len(rep["mismatch"]),
                                                          len(rep["missing"])))
    for m in rep["mismatch"][:10]:
        print("  MISMATCH", m)
    print("REPRO %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def full_run(export_dir):
    if not PREREG_RUN006_RATIFIED:
        raise SystemExit("REFUSING: PREREG_RUN006 is not ratified. Record the ratification in "
                         "the Decision Log and set PREREG_RUN006_RATIFIED to its DEC- id.")
    _check_pins()
    prov = ev.provenance()
    if prov["dirty"]:
        raise SystemExit("REFUSING: working tree is dirty; results must map to a commit.")
    man = os.path.join(export_dir, "MANIFEST.json")
    gts = [f["file"] for f in json.load(io.open(man, encoding="utf-8"))["groundtruth"]
           if f["file"].endswith(".jsonl")]
    if len(gts) != 1:
        raise Run006Error("expected one ground-truth jsonl in the Run 006 export")
    qa = frozen.FrozenQuery(frozen.RUN004, frozen.RUN005, export_dir)
    base, ep, fleet, info = ev.assemble(qa)
    if ev.dataset_sha(base, ep, fleet) not in ACCEPTED_DATASET_SHAS:
        raise Run006Error("Run 004/005 dataset no longer reproduces Phase 3")
    dr0, adm, rep006, bounds = assemble_run006(qa, os.path.join(export_dir, gts[0]))
    n_adm = sum(1 for a in adm.values() if a["admitted"])
    print("Run 006: %d episodes, %d admitted, %d DR0 windows" % (len(adm), n_adm, len(dr0)))
    for w in windows.MODEL_FEATURES:
        if "fport" in w:
            raise Run006Error("a model feature refers to fport: %s" % w)
    p3 = load_phase3_scores()
    cells = [(m, f, a) for f, a in ev.PREREG["feature_sets"] for m in ev.PREREG["models"]]
    gate = {"compared": 0, "mismatch": [], "missing": []}
    scores = []
    for strict in (False, True):
        scores += score_cells(base, ep, dr0, strict, cells, p3, gate)
    if gate["mismatch"] or gate["missing"]:
        raise Run006Error("REPRODUCTION GATE FAILED: %d mismatches, %d missing -- Run 006 "
                          "is not scored" % (len(gate["mismatch"]), len(gate["missing"])))
    rng = random.Random(SEED_RUN006)
    results = []
    for name, fam, ab in cells:
        for cond in ("admitted60", "strict57"):
            for scheme in ("cv", "reference"):
                rows = [s for s in scores if (s["model"], s["family"], s["ablation"],
                                              s["condition"], s["scheme"]) ==
                        (name, fam, ab, cond, scheme)]
                results.append({"model": name, "family": fam, "ablation": ab,
                                "condition": cond, "scheme": scheme, "headlines": dict(
                                    (h, unpaired_metrics(rows, p, n, rng))
                                    for h, (p, n) in HEADLINES.items())})
    # drift control: admitted fleet during Run 006, fold-0 admitted60 models
    p3res = json.load(io.open(os.path.join(PHASE3_DIR, "results.json"), encoding="utf-8"))
    p3fpr = dict(((x["model"], x["family"], x["ablation"]), x["fpr"])
                 for x in p3res["supplementary_fleet_fpr"])
    # The fleet window ends at run_end itself, not run_end + 1 s (ratified by Shawn
    # 2026-10-05): the two writers stamp the same frame up to ~0.25 s apart, and a
    # HELTEC_1 frame at 15:10:54.28 straddled run_end + 1 s (adr_uplink inside,
    # network_stats outside), which the DEC-060 guard correctly refuses. Drift control
    # only; the DR0 build keeps run_end + 1 s (Node2 is silent after run_end).
    fleet_stop = (dt.datetime.fromisoformat(bounds[1]) - dt.timedelta(seconds=1)).isoformat()
    fleet6, _ = windows.build_baseline(qa, bounds[0], fleet_stop,
                                       [getattr(roster, n) for n in ev.ADMITTED],
                                       ev.PREREG["window_secs"])
    train0, _ = ev.split(base, ep, 0, False)
    drift = []
    for fam, ab in ev.PREREG["feature_sets"]:
        Xtr, _ = ev.encode(train0, fam, ab)
        Xfl, _ = ev.encode(fleet6, fam, ab)
        for name in ev.PREREG["models"]:
            _, f = ev.score(ev.fit_model(name, Xtr), Xfl)
            fpr = float(np.mean(f))
            ref = p3fpr[(name, fam, ab)]
            drift.append({"model": name, "family": fam, "ablation": ab, "fpr_run006": fpr,
                          "fpr_phase3": ref, "delta": fpr - ref,
                          "drift_flag": abs(fpr - ref) > 0.05, "windows": int(len(f))})
    # DEC-072 D2: fPort-0 by class
    fp0 = {"run006_dr0_per_episode": dict((str(e), a["fport0"]) for e, a in adm.items()),
           "meta_payload_len_mode": {}}
    for label, rs in (("run005_attack", [r for r in ep if r["_arm"] == "attack"]),
                      ("run005_honest", [r for r in ep if r["_arm"] == "honest"]),
                      ("run006_dr0", dr0)):
        vals = {}
        for r in rs:
            vals[str(r.get("meta_payload_len_mode"))] = vals.get(str(r.get("meta_payload_len_mode")), 0) + 1
        fp0["meta_payload_len_mode"][label] = vals
    prov.update(prereg_run006_sha256=prereg_sha(), prereg_run006_ratified=PREREG_RUN006_RATIFIED,
                run006_export=os.path.basename(export_dir),
                run006_manifest_sha256=ev._sha_file(man), run006_bounds=bounds,
                drift_window=(bounds[0], fleet_stop),
                reproduction_gate={"compared": gate["compared"], "mismatch": 0, "missing": 0})
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = os.path.join(OUT_ROOT, "%s-%s" % (stamp, prov["commit"][:7]))
    os.makedirs(out_dir)
    json.dump({"provenance": prov, "prereg_run006": PREREG_RUN006, "admission": adm,
               "assembly": rep006, "results": results, "verdict": verdict(results),
               "drift_control": drift, "fport0": fp0},
              io.open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8"),
              indent=1, default=str)
    with gzip.open(os.path.join(out_dir, "window_scores.csv.gz"), "wt", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(scores[0].keys()))
        w.writeheader()
        w.writerows(scores)
    with io.open(os.path.join(out_dir, "SHA256SUMS"), "w", encoding="utf-8") as fh:
        for n in ("results.json", "window_scores.csv.gz"):
            fh.write("%s  %s\n" % (ev._sha_file(os.path.join(out_dir, n)), n))
    print("VERDICT %s" % verdict(results)["verdict"])
    print("RESULTS %s" % out_dir)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--print-prereg", action="store_true")
    ap.add_argument("--repro", action="store_true")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--export")
    a = ap.parse_args()
    if a.print_prereg:
        print(json.dumps(PREREG_RUN006, indent=1))
        print("sha256 %s" % prereg_sha())
    elif a.repro:
        sys.exit(repro(a.quick))
    elif a.run:
        if not a.export:
            raise SystemExit("--run needs --export <Run 006 export dir>")
        sys.exit(full_run(os.path.expanduser(a.export)))
    else:
        print(__doc__)
