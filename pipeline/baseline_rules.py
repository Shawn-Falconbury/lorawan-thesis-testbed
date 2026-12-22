#!/usr/bin/env python3
"""Exploratory rule-based baseline (DEC-076). No training, no thresholds.

The discriminating signal of Mechanism B is close to deterministic in the protocol, so
the obvious question is what the one-class models add over a rule. Two rules, fixed from
protocol semantics in DEC-076 before this script existed, are scored on the same frozen
windows the models saw:

    R1  NACK            any LinkADRAns in the window has datarate_ack == 0
    R2  bare keepalive  an ADRACKReq in the window was answered by a downlink with no MAC
                        commands (ack == 0 guard; features.downlink_shape_features)
    R3  R1 or R2

EXPLORATORY, NOT PRE-REGISTERED: Run 005 and Run 006 had already been examined. The rules
are not tuned and every result is reported, including benign windows any rule flags.

    python3 baseline_rules.py --run --export ~/thesis-data/2026-10-05-run-006
"""
import argparse
import datetime as dt
import hashlib
import io
import json
import os
import random
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import evaluate as ev            # noqa: E402  -- frozen-export assembly, _auc, provenance
import evaluate_run006 as r6     # noqa: E402  -- Run 006 assembly and admission
import frozen                    # noqa: E402
import roster                    # noqa: E402
import windows                   # noqa: E402

DECISION = "DEC-076"
SEED = 20261005
RESAMPLES = 2000
OUT_ROOT = os.path.expanduser("~/thesis-data/rules-baseline")


def r1(row):
    return row.get("datarate_ack_min") is not None and int(row["datarate_ack_min"]) == 0


def r2(row):
    return row.get("dl_bare_at_adrackreq") is not None and int(row["dl_bare_at_adrackreq"]) == 1


RULES = {"R1_nack": r1, "R2_bare_keepalive": r2, "R3_either": lambda row: r1(row) or r2(row)}

HEADLINES_005 = ev.PREREG["headlines"]          # attack-* vs benign-* (paired honest arm)
HEADLINES_006 = r6.HEADLINES                    # attack-* vs dr0-*


def metrics(pos, neg, rule, rng):
    """pos/neg: lists of window rows. Groups are pairs (Run 005) or episodes (Run 006),
    resampled independently within each class for the AUC interval."""
    if not pos or not neg:
        return {"pos": len(pos), "neg": len(neg), "roc_auc": None}
    fp = [1.0 if rule(r) else 0.0 for r in pos]
    fn_ = [1.0 if rule(r) else 0.0 for r in neg]
    tp, fp_n = int(sum(fp)), int(sum(fn_))
    tpr, fpr = tp / len(pos), fp_n / len(neg)
    f1 = 2 * tp / float(2 * tp + fp_n + (len(pos) - tp)) if (tp + fp_n + len(pos)) else None
    gP, gN = {}, {}
    for r, s in zip(pos, fp):
        gP.setdefault(r["_pair"], []).append(s)
    for r, s in zip(neg, fn_):
        gN.setdefault(r["_pair"], []).append(s)
    kP, kN = sorted(gP), sorted(gN)
    boots = []
    for _ in range(RESAMPLES):
        bp = [v for _ in kP for v in gP[kP[rng.randint(0, len(kP) - 1)]]]
        bn = [v for _ in kN for v in gN[kN[rng.randint(0, len(kN) - 1)]]]
        boots.append(ev._auc(bp, bn))
    return {"pos": len(pos), "neg": len(neg), "tp": tp, "fp": fp_n,
            "tpr": tpr, "fpr": fpr, "f1_balanced": f1,
            "roc_auc": ev._auc(fp, fn_),
            "roc_auc_ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))]}


def fleet_report(rows, label):
    out = {"windows": len(rows)}
    for name, rule in RULES.items():
        hits = [r for r in rows if rule(r)]
        out[name] = {"flagged": len(hits), "fpr": len(hits) / float(len(rows)) if rows else None,
                     "flagged_windows": [{"dev_eui": r.get(windows.CANON), "w_start": str(r.get("w_start")),
                                          "stratum": r.get("stratum")} for r in hits]}
    print("  fleet %-8s windows %5d  R1 %d  R2 %d  R3 %d" % (label, len(rows), out["R1_nack"]["flagged"],
          out["R2_bare_keepalive"]["flagged"], out["R3_either"]["flagged"]))
    return out


def run(export_dir):
    prov = ev.provenance()
    if prov["dirty"]:
        raise SystemExit("REFUSING: working tree is dirty; results must map to a commit.")
    man = os.path.join(export_dir, "MANIFEST.json")
    gts = [f["file"] for f in json.load(io.open(man, encoding="utf-8"))["groundtruth"] if f["file"].endswith(".jsonl")]
    qa = frozen.FrozenQuery(frozen.RUN004, frozen.RUN005, export_dir)
    base, ep, fleet5, _ = ev.assemble(qa)
    dsha = ev.dataset_sha(base, ep, fleet5)
    if dsha not in r6.ACCEPTED_DATASET_SHAS:
        raise SystemExit("REFUSING: Run 004/005 dataset no longer reproduces Phase 3")
    dr0, adm, _, bounds = r6.assemble_run006(qa, os.path.join(export_dir, gts[0]))
    fleet_stop = (dt.datetime.fromisoformat(bounds[1]) - dt.timedelta(seconds=1)).isoformat()
    fleet6, _ = windows.build_baseline(qa, bounds[0], fleet_stop,
                                       [getattr(roster, n) for n in ev.ADMITTED], ev.PREREG["window_secs"])
    print("assembled: Run004 baseline %d, Run005 episodes %d, Run005 fleet %d, Run006 DR0 %d, Run006 fleet %d"
          % (len(base), len(ep), len(fleet5), len(dr0), len(fleet6)))
    rng = random.Random(SEED)
    res = {"run005_paired": {}, "run006_dr0": {}}
    for name, rule in RULES.items():
        res["run005_paired"][name] = {}
        res["run006_dr0"][name] = {}
        for h, (p, n) in HEADLINES_005.items():
            res["run005_paired"][name][h] = metrics([r for r in ep if r["stratum"] == p],
                                                    [r for r in ep if r["stratum"] == n], rule, rng)
        for h, (p, n) in HEADLINES_006.items():
            res["run006_dr0"][name][h] = metrics([r for r in ep if r["stratum"] == p],
                                                 [r for r in dr0 if r["stratum"] == n], rule, rng)
        for src, H in (("run005_paired", HEADLINES_005), ("run006_dr0", HEADLINES_006)):
            print("  %-17s %-13s %s" % (name, src, "  ".join(
                "%s TPR %.2f FPR %.2f AUC %s" % (h, res[src][name][h]["tpr"], res[src][name][h]["fpr"],
                                                 "%.2f" % res[src][name][h]["roc_auc"]) for h in H)))
    fleet = {"run004_baseline": fleet_report(base, "run004"), "run005_fleet": fleet_report(fleet5, "run005"),
             "run006_fleet": fleet_report(fleet6, "run006")}
    prov.update(decision=DECISION, seed=SEED, dataset_sha256=dsha,
                run006_export=os.path.basename(export_dir), run006_manifest_sha256=ev._sha_file(man),
                run006_admitted=sum(1 for a in adm.values() if a["admitted"]), fleet006_window=(bounds[0], fleet_stop))
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = os.path.join(OUT_ROOT, "%s-%s" % (stamp, prov["commit"][:7]))
    os.makedirs(out_dir)
    json.dump({"provenance": prov, "status": "exploratory, not pre-registered (DEC-076)",
               "rules": {"R1_nack": "datarate_ack_min == 0", "R2_bare_keepalive": "dl_bare_at_adrackreq == 1",
                         "R3_either": "R1 or R2"},
               "results": res, "fleet_false_alarms": fleet},
              io.open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8"), indent=1, default=str)
    with io.open(os.path.join(out_dir, "SHA256SUMS"), "w", encoding="utf-8") as fh:
        fh.write("%s  results.json\n" % ev._sha_file(os.path.join(out_dir, "results.json")))
    print("RESULTS %s" % out_dir)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--export")
    a = ap.parse_args()
    if not a.run or not a.export:
        print(__doc__)
    else:
        run(os.path.expanduser(a.export))
