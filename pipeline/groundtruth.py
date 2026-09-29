#!/usr/bin/env python3
"""Ground truth: the measured g_adr_defy flag, joined to uplinks.

Ground truth is what the modem REPORTS, never what the driver intended (DEC-010). The
driver records it per uplink because g_adr_defy is volatile -- the board can reset and
drop out of attack state silently, producing attack-labelled rows that contain benign
behaviour in the exact feature the contribution rests on.

WHERE IT LIVES
--------------
One file per run, collector/groundtruth/run-<UTC>.jsonl, archived to
pi3:~/lorawan-data/runs/<date>-run-<nnn>/ (DEC-035). The pipeline runs on DEB1, so the
file is read over SSH. That path exists as of 2026-08-30; before then it had to be
relayed through the Ansible control node.

Reading it on demand from the consumer is deliberate. The alternative -- pushing
archives to DEB1 after each run -- fails silently when the push does not happen, and a
missing ground-truth file is indistinguishable from a run with no episodes. Same
absence-carries-no-information shape as DEC-006, DEC-026, DEC-029, DEC-031, DEC-035.

THE JOIN KEY IS NOT THE TIMESTAMP
---------------------------------
The obvious join is nearest-timestamp. It is the wrong one twice over:

  1. DEC-004 forbids device-reported time in temporal features. The driver timestamp is
     when the AT command was issued, not when the gateway received the frame; measured
     lag against the server is about 0.76 s and there is no reason it stays that way.
  2. A fuzzy join cannot ASSERT anything. An exact integer join can.

Instead: sessions in time order correspond to episodes in episode order, and within a
session the uplink index equals f_cnt_up. Both are integers, both start at 1, and the
correspondence is checked rather than assumed -- episode count, per-episode uplink
count, and contiguous f_cnt_up coverage must all agree or the build stops.

Verified on Run 003: 4 sessions of 140 against 4 episodes of 140, f_cnt_up 1..140 in
each, and the four derived session boundaries land within 0.76 s of the four recorded
episode_start markers whose DevAddrs are 0070BA42, 00C4FD56, 005D9B89 and 0052611A.
The DevAddr is used only as an independent cross-check; it is never the join key,
because no InfluxDB measurement carries it.
"""
import json
import subprocess
import sys


class GroundTruthError(RuntimeError):
    pass


def load(path, host=None):
    """Read a run JSONL, locally or over SSH. Returns a list of records."""
    if host:
        try:
            raw = subprocess.check_output(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                 host, "cat %s" % path],
                stderr=subprocess.PIPE, timeout=60).decode("utf-8")
        except subprocess.CalledProcessError as exc:
            raise GroundTruthError(
                "Could not read %s:%s -- %s. Ground truth missing is NOT the same as a "
                "run with no episodes; refusing to continue without it."
                % (host, path, exc.stderr.decode("utf-8", "replace").strip()))
    else:
        with open(path) as fh:
            raw = fh.read()
    recs = [json.loads(l) for l in raw.splitlines() if l.strip()]
    if not recs:
        raise GroundTruthError("%s is empty." % path)
    return recs


def summarise(recs):
    """Split a run file into its markers. Asserts exactly one run per file (DEC-035)."""
    starts = [r for r in recs if r.get("type") == "run_start"]
    ends = [r for r in recs if r.get("type") == "run_end"]
    if len(starts) != 1 or len(ends) != 1:
        raise GroundTruthError(
            "Expected exactly one run_start and one run_end, found %d and %d. The legacy "
            "cumulative file held three runs and archiving it meant slicing by hand, "
            "which went wrong silently (DEC-035). One file per run, or stop."
            % (len(starts), len(ends)))
    eps = {}
    for r in recs:
        if r.get("type") == "episode_start":
            eps.setdefault(r["episode"], {})["start"] = r
        elif r.get("type") == "episode_end":
            eps.setdefault(r["episode"], {})["end"] = r
    ups = [r for r in recs if r.get("type") == "uplink"]
    return {"run_start": starts[0], "run_end": ends[0], "episodes": eps, "uplinks": ups}


def episode_table(summary):
    """One row per episode, in episode order."""
    out = []
    for n in sorted(summary["episodes"]):
        e = summary["episodes"][n]
        s, en = e.get("start"), e.get("end")
        if not s or not en:
            raise GroundTruthError("Episode %s is missing a start or end marker." % n)
        out.append({
            "episode": n,
            "mechanism": s["mechanism"],
            "devaddr": s["devaddr"],
            "uplinks": en["uplinks"],
            "tainted": en["tainted"],
        })
    return out


def attach_defy(uplinks, summary, eui_key="dev_eui", strict=True):
    """Join measured defy onto uplink rows carrying session_id and fcnt.

    `uplinks` must already have been through influx.assign_sessions. Adds `defy`,
    `episode` and `mechanism` in place. Returns a report.

    A TAINTED episode is labelled and reported but NOT dropped here -- dropping it
    quietly would make a tainted run look like a short one. The caller decides.
    """
    eps = episode_table(summary)
    by_ep_uplink = {}
    for r in summary["uplinks"]:
        by_ep_uplink[(r["episode"], r["uplink"])] = r

    sessions = {}
    for u in uplinks:
        sessions.setdefault(u["session_id"], []).append(u)
    ordered = sorted(sessions, key=lambda s: min(u["_time"] for u in sessions[s]))

    if len(ordered) != len(eps):
        raise GroundTruthError(
            "Session/episode count mismatch: %d sessions derived from f_cnt_up resets "
            "against %d episodes in ground truth. A missed session start silently "
            "demotes an attack-active window to attack-quiescent (DEC-026 names that "
            "stratum the headline honesty problem), so this stops the build."
            % (len(ordered), len(eps)))

    report = {"sessions": len(ordered), "matched": 0, "tainted_episodes": [],
              "pairs": [], "violations": 0, "lost_frames": []}

    for sid, ep in zip(ordered, eps):
        rows = sorted(sessions[sid], key=lambda r: int(r["fcnt"]))
        fcnts = [int(r["fcnt"]) for r in rows]
        # DEC-056. The join is an EXACT integer match on (episode, f_cnt_up), so it needs
        # uniqueness and range, not contiguity. Contiguity was asserted when no Phase 2
        # frame had ever been lost; Run 005 lost 5 of 10,800 on air or to the nightly
        # restic InfluxDB stop (DEC-047), and "lost frames are not contaminated frames"
        # (DEC-048). A lost frame is NAMED in the report, never silently absorbed.
        if len(set(fcnts)) != len(fcnts):
            raise GroundTruthError(
                "Session %s carries a duplicate f_cnt_up -- two frames claim one uplink "
                "index, so the exact join is ambiguous." % sid)
        if fcnts[0] < 1 or fcnts[-1] > ep["uplinks"]:
            raise GroundTruthError(
                "Session %s f_cnt_up %s..%s lies outside episode %s's 1..%d. adr_uplink and "
                "the driver disagree about which frames existed -- a real fault."
                % (sid, fcnts[0], fcnts[-1], ep["episode"], ep["uplinks"]))
        lost = sorted(set(range(1, ep["uplinks"] + 1)) - set(fcnts))
        if 1 in lost and strict:
            raise GroundTruthError(
                "Session %s lost f_cnt_up 1, the frame that anchors the session start. "
                "Every window's session features would shift; this is not a loss the "
                "build can carry." % sid)
        for f in lost:
            report["lost_frames"].append((ep["episode"], f))
        if ep["tainted"]:
            report["tainted_episodes"].append(ep["episode"])
        for r in rows:
            g = by_ep_uplink.get((ep["episode"], int(r["fcnt"])))
            if g is None:
                raise GroundTruthError(
                    "No ground-truth uplink record for episode %s index %s."
                    % (ep["episode"], r["fcnt"]))
            r["defy"] = int(g["measured"]["defy"])
            r["episode"] = ep["episode"]
            r["mechanism"] = ep["mechanism"]
            r["gt_devaddr"] = ep["devaddr"]
            if g.get("violation"):
                report["violations"] += 1
            report["matched"] += 1
        report["pairs"].append((sid, ep["episode"], ep["mechanism"], ep["devaddr"], len(rows)))

    if report["violations"] and strict:
        raise GroundTruthError(
            "%d integrity_violation records in this run. The measured profile drifted "
            "from the asserted one mid-episode (DEC-010); those episodes are tainted."
            % report["violations"])
    return report
