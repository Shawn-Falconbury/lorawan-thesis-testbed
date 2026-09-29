#!/usr/bin/env python3
"""Pre-registered cross-validation folds for Phase 3 (DEC-056).

WRITTEN AND COMMITTED BEFORE ANY MODEL IS FIT. That ordering is the point: the fold
table is part of the analysis design, and a table chosen after seeing results is a
selection. The committed JSON (folds_run005.json) is the authority; this module
regenerates it from the ground-truth file and REFUSES if the two disagree, so neither
a Python RNG change nor an edited JSON can move a pair silently.

DESIGN (DEC-056)
----------------
- Unit is the admitted PAIR (DEC-048). Pair k = episodes 2k-1 and 2k; asserted, not
  assumed: each pair must hold exactly one `honest` and one `mech_b` episode.
- 5 folds x 12 pairs. Both arms of a pair are always in the same fold.
- Stratified on within-pair ORDER. Run 005 is 35 attack-first / 25 honest-first
  (seed 20260924, drawn and not re-rolled), which splits as exactly 7 / 5 per fold.
- Seeded permutation within each stratum, round-robin into folds.
- Strict-57 sensitivity (DEC-055): the SAME assignment with pairs 10, 15, 43 removed.
  Not a re-draw, which would confound the admission reading with the fold draw.

TRAIN/TEST per fold k: train = Run 004 baseline + honest arms of folds != k;
test = honest AND attack arms of fold k. Every honest arm is scored exactly once.

    python3 folds.py --write      # one time, before any fit
    python3 folds.py --check      # every later build
"""
import argparse
import hashlib
import io
import json
import os
import random
import sys

SEED = 20260929              # pre-registration date; chosen before any model exists
N_FOLDS = 5
STRICT_REMOVED = (10, 15, 43)   # DEC-055: retransmitted-ADRACKReq pairs
HERE = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(HERE, "folds_run005.json")
GT_DEFAULT = os.path.expanduser(
    "~/thesis-data/2026-09-28-run-005/groundtruth__run-20260924T211059Z.jsonl")
GT_SHA = "f8c1837b6256c2f6646913026aafbca58a2f9a00cb54b48f26c9742941c3aa94"


class FoldError(RuntimeError):
    pass


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def pairs_from_groundtruth(path):
    if _sha(path) != GT_SHA:
        raise FoldError("%s sha256 does not match the archived Run 005 ground truth" % path)
    eps = {}
    for line in io.open(path, encoding="utf-8"):
        r = json.loads(line)
        if r.get("type") == "episode_start":
            eps.setdefault(r["episode"], {})["mechanism"] = r["mechanism"]
        elif r.get("type") == "episode_end":
            eps.setdefault(r["episode"], {}).update(uplinks=r["uplinks"], tainted=r["tainted"])
    if sorted(eps) != list(range(1, 121)):
        raise FoldError("expected episodes 1..120, found %d" % len(eps))
    pairs = []
    for k in range(1, 61):
        a, b = eps[2 * k - 1], eps[2 * k]
        if {a["mechanism"], b["mechanism"]} != {"honest", "mech_b"}:
            raise FoldError("pair %d is not one honest + one mech_b: %s / %s"
                            % (k, a["mechanism"], b["mechanism"]))
        for e in (a, b):
            if e.get("tainted") is not False or e.get("uplinks") != 90:
                raise FoldError("pair %d has an arm that is tainted or short" % k)
        pairs.append({"pair": k, "episodes": [2 * k - 1, 2 * k],
                      "order": "attack_first" if a["mechanism"] == "mech_b" else "honest_first",
                      "honest_episode": 2 * k - 1 if a["mechanism"] == "honest" else 2 * k,
                      "attack_episode": 2 * k - 1 if a["mechanism"] == "mech_b" else 2 * k})
    return pairs


def assign(pairs, seed=SEED):
    rng = random.Random(seed)
    fold_of = {}
    for stratum in ("attack_first", "honest_first"):
        ids = sorted(p["pair"] for p in pairs if p["order"] == stratum)
        rng.shuffle(ids)
        for i, pid in enumerate(ids):
            fold_of[pid] = i % N_FOLDS
    out = []
    for p in pairs:
        q = dict(p)
        q["fold"] = fold_of[p["pair"]]
        q["strict57"] = p["pair"] not in STRICT_REMOVED
        out.append(q)
    return out


def validate(table):
    pairs = table["pairs"]
    errs = []
    if sorted(p["pair"] for p in pairs) != list(range(1, 61)):
        errs.append("pairs are not exactly 1..60")
    for k in range(N_FOLDS):
        f = [p for p in pairs if p["fold"] == k]
        af = sum(1 for p in f if p["order"] == "attack_first")
        if len(f) != 12 or af != 7:
            errs.append("fold %d has %d pairs, %d attack-first (want 12, 7)" % (k, len(f), af))
    if sum(1 for p in pairs if not p["strict57"]) != 3:
        errs.append("strict-57 does not remove exactly 3 pairs")
    if errs:
        raise FoldError("; ".join(errs))


def build(gt_path=GT_DEFAULT):
    t = {"design": "DEC-056", "seed": SEED, "n_folds": N_FOLDS,
         "groundtruth_sha256": GT_SHA, "strict57_removed": list(STRICT_REMOVED),
         "pairs": assign(pairs_from_groundtruth(gt_path))}
    validate(t)
    return t


def load(check=True, gt_path=GT_DEFAULT):
    """The committed table. With check=True, regenerate and refuse on any difference."""
    t = json.load(io.open(TABLE, encoding="utf-8"))
    validate(t)
    if check and build(gt_path) != t:
        raise FoldError("committed %s differs from the regenerated table -- a pair has "
                        "moved. Do not overwrite; find out why." % os.path.basename(TABLE))
    return t


def split(table, fold, strict57=False):
    """Episode numbers for one fold: (train_honest, test_honest, test_attack)."""
    ps = [p for p in table["pairs"] if p["strict57"] or not strict57]
    train = sorted(p["honest_episode"] for p in ps if p["fold"] != fold)
    th = sorted(p["honest_episode"] for p in ps if p["fold"] == fold)
    ta = sorted(p["attack_episode"] for p in ps if p["fold"] == fold)
    if set(train) & set(th):
        raise FoldError("fold %d: an honest arm is in both train and test" % fold)
    return train, th, ta


def summary(t):
    for k in range(N_FOLDS):
        f = sorted(p["pair"] for p in t["pairs"] if p["fold"] == k)
        s = [p for p in f if p not in STRICT_REMOVED]
        print("  fold %d  pairs %s  (strict57: %d)" % (k, f, len(s)))
    tot = set()
    for k in range(N_FOLDS):
        tot |= set(split(t, k)[1])
    print("  honest arms scored exactly once: %s" % (len(tot) == 60))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--gt", default=GT_DEFAULT)
    a = ap.parse_args()
    if a.write:
        if os.path.exists(TABLE):
            sys.exit("REFUSING: %s exists. It is pre-registered; it is not rewritten." % TABLE)
        t = build(a.gt)
        io.open(TABLE, "w", encoding="utf-8").write(json.dumps(t, indent=1, sort_keys=True) + "\n")
        print("wrote %s" % TABLE)
        summary(t)
    elif a.check:
        summary(load(True, a.gt))
        print("FOLDS CHECK PASS")
    else:
        print(__doc__)
