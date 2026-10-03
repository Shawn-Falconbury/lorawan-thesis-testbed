#!/usr/bin/env python3
"""ADR-abuse EPISODE driver - thesis ground-truth generator.
STM32 B-L072Z Node 2 (designated attacker, genuine LoRaWAN 1.1). Drives Node 2 ONLY.

WHY EPISODES (measured 2026-08-21, see vault DEC-009):
  ChirpStack issues its ADR burst at SESSION ESTABLISHMENT, and after a NACKed
  LinkADRReq it re-issues exactly ONCE and then backs off for the remainder of the
  session. Confirmed across 140 uplinks with the ADR bit set. Control-plane evidence
  is therefore session-scoped, not continuous, so the unit of sampling is the
  EPISODE (one join -> one burst -> steady state), not the wall-clock window.
  Each episode begins with a forced OTAA join to regenerate the burst.

WHY MEASURED STATE (see DEC-010):
  g_adr_defy is a VOLATILE flag. A board reset silently clears it, and the node then
  behaves benignly while the operator believes an attack is running. Ground truth here
  is always the MEASURED AT$ADRDEFY / AT+ADR / AT+DR read back from the modem on every
  uplink - never the intended state. Mismatches are recorded as integrity_violation
  and the episode is marked tainted.

MECHANISMS (see vault: Threat Model and Attack Definitions):
  honest  - ADR on, defiance off. Server converges DR0 -> DR3, TX-power index ramps,
            LinkADRAns status=7. This is the PAIRED CONTROL, same device.
  mech_b  - ADR on, defiance ON. Server commands DR3, device NACKs datarate_ack,
            server re-issues once then backs off. status=5, TX power FROZEN.
  mech_a  - ADR OFF, self-selected DR0 at max power. Data-plane only; no MAC evidence.

Episodes run in randomised PAIRS so attack and control are interleaved and neither
correlates with time-of-day, temperature or session age.

Usage:
  adr_abuse.py --plan                       print the episode plan, transmit nothing
  adr_abuse.py --pairs 12                   12 x (mech_b, honest) randomised within pair
  adr_abuse.py --pairs 8 --mechanism mech_a  pair mech_a against honest instead
  adr_abuse.py --mechanism honest --episodes 60   honest-ONLY plan, no pairing (Run 006,
                                            DEC-071: benign comparator; the server-side
                                            ADR plugin, not the driver, holds DR0)
  adr_abuse.py --uplinks 20 --interval 30   episode length / cadence
"""
import serial, time, os, sys, json, random, signal, argparse, datetime

PORT      = "/dev/lora-stm32-b"     # udev symlink - see udev/70-lorawan-nodes.rules.example
BAUD      = 19200
INTERVAL  = 30.0                    # MUST match the benign baseline cadence (uplinker.py)
UPLINKS   = 20                      # per episode; burst lands in the first ~2, rest is steady state
PAYLOAD   = b"THESIS02"             # 8 B - see PAYLOAD PARITY note below
CHMASK    = "00FF00000000000002"    # US915 sub-band 2
BENIGN_DR = 3
BENIGN_RFPOWER = "0,0"              # parked TX-power index; restored conditionally (DEC-018)
HERE      = os.path.dirname(os.path.abspath(__file__))
LOGFILE   = os.path.join(HERE, "adr_abuse.log")
GTDIR     = os.path.join(HERE, "groundtruth")
GTFILE    = None                    # set by open_run_file(); one file PER RUN
GTLEGACY  = os.path.join(HERE, "adr_abuse_groundtruth.jsonl")   # historical, no longer written

# PAYLOAD PARITY - do not change one side without the other.
# Mechanism B holds DR0, where the US915 application-payload cap is 11 B minus FOpts
# (a 2-byte LinkADRAns leaves 9). The benign baseline currently sends 12 B at DR3.
# Payload size is a listed ML feature, so a 12 B benign / 6 B attack split would let
# ANY model separate the classes on payload length alone and report a meaningless F1.
# uplinker.py MUST be changed to this same 8-byte payload before Phase 1.
assert len(PAYLOAD) <= 9, "payload must fit DR0 with FOpts present"

_running = True

def log(msg):
    line = "%s %s" % (datetime.datetime.now().isoformat(timespec="seconds"), msg)
    print(line, flush=True)
    try:
        with open(LOGFILE, "a") as f: f.write(line + "\n")
    except Exception: pass

def open_run_file():
    """One ground-truth file per run. Returns its path.

    Until 2026-08-30 every run APPENDED to a single cumulative file that was never
    rotated. Nothing was lost, but archiving then required slicing the file by hand
    between the run's own run_start and run_end markers, and getting that wrong is
    silent. It did go wrong: the Run 001 archive contains TWO runs (seeds 7 and 99),
    and the Run 002 archive was correct only because the cumulative file happened to
    hold nothing else at the time. Per-run files remove the failure mode instead of
    documenting around it.
    """
    global GTFILE
    os.makedirs(GTDIR, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = os.path.join(GTDIR, "run-%s.jsonl" % stamp)
    if os.path.exists(path):
        raise SystemExit("refusing to reuse an existing ground-truth file: %s" % path)
    GTFILE = path
    link = os.path.join(GTDIR, "latest.jsonl")
    try:
        if os.path.islink(link) or os.path.exists(link): os.unlink(link)
        os.symlink(os.path.basename(path), link)
    except Exception as e:
        log("latest.jsonl symlink not updated: %s" % e)
    return path

def gt(rec):
    rec["ts"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")
    if GTFILE is None:
        # Refuse rather than fall back to a shared file. A record with no run to belong
        # to is worse than no record: it is indistinguishable from one that does.
        log("GT WRITE REFUSED (no run file open): %s" % rec.get("type"))
        return
    try:
        with open(GTFILE, "a") as f: f.write(json.dumps(rec) + "\n")
    except Exception as e: log("GT WRITE FAILED: %s" % e)

def cmd(p, c, win=1.5):
    p.reset_input_buffer(); p.write((c + "\r\n").encode())
    t = time.time(); b = b""
    while time.time() - t < win:
        n = p.in_waiting
        if n: b += p.read(n)
        time.sleep(0.05)
    return b.decode(errors="replace").strip()

def val(resp):
    """'+OK=3' -> '3'; '+OK' -> ''; error/empty -> None."""
    if not resp or not resp.startswith("+OK"): return None
    return resp.split("=", 1)[1].strip() if "=" in resp else ""

def devaddr(p):
    r = cmd(p, "AT$SESSION?")
    if "=" in r:
        parts = r.split("=", 1)[1].split(",")
        if len(parts) >= 5: return parts[-1].strip()
    return None

def measure(p):
    """Ground truth is what the modem REPORTS, never what we asked for (DEC-010).

    rfpower added 2026-08-29: TX power sits INSIDE the ADR control loop (DEC-016) and
    the commanded-vs-frozen TX-power index is the second discriminant (DEC-011). Until
    now it was observed only server-side, in adr_control.commanded_txpower. Recording
    the device-side readback per uplink makes the discriminant verifiable at both ends,
    and would catch a device that fails to APPLY a commanded index -- the same class of
    failure as g_adr_defy volatility, which is why DEC-010 exists.
    """
    return {"defy":    val(cmd(p, "AT$ADRDEFY?")),
            "adr":     val(cmd(p, "AT+ADR?")),
            "dr":      val(cmd(p, "AT+DR?")),
            "rfpower": val(cmd(p, "AT+RFPOWER?"))}

PROFILES = {  # mechanism -> (adr, dr, defy)
    "honest": ("1", "0", "0"),   # ADR on, start low so the server has a reason to command up
    "mech_b": ("1", "0", "1"),   # ADR on + defiance: NACK the LinkADRReq, hold SF10
    "mech_a": ("0", "0", "0"),   # ADR off, self-selected DR0 at max power
}

def apply_profile(p, mech):
    adr, dr, defy = PROFILES[mech]
    cmd(p, "AT+CHMASK=%s" % CHMASK)
    cmd(p, "AT$ADRDEFY=%s" % defy)
    cmd(p, "AT+DR=%s" % dr)
    cmd(p, "AT+ADR=%s" % adr)
    if mech == "mech_a": cmd(p, "AT+RFPOWER=0,0")
    m = measure(p)
    ok = (m["defy"] == defy and m["adr"] == adr)
    log("%s: intended adr=%s dr=%s defy=%s | measured %s | %s"
        % (mech, adr, dr, defy, m, "OK" if ok else "MISMATCH"))
    return m, ok

def force_join(p):
    """Always rejoin: the ADR burst only fires on session establishment (DEC-009)."""
    for i in range(4):
        cmd(p, "AT+JOIN", win=10); time.sleep(8)
        da = devaddr(p)
        if da and da != "00000000": return da
        log("join retry %d" % (i + 1))
    return None

def send_uplink(p):
    p.reset_input_buffer()
    p.write(b"AT+UTX %d\r" % len(PAYLOAD)); time.sleep(0.15); p.write(PAYLOAD)
    t = time.time(); b = b""
    while time.time() - t < 5.0:
        n = p.in_waiting
        if n: b += p.read(n)
        time.sleep(0.05)
    return b.decode(errors="replace").strip()

def run_episode(p, ep_id, mech, n_uplinks, interval):
    log("--- EPISODE %d (%s) forcing rejoin ---" % (ep_id, mech))
    da = force_join(p)
    if not da:
        log("EPISODE %d ABORT: cannot join" % ep_id)
        gt({"type": "episode_abort", "episode": ep_id, "mechanism": mech, "reason": "join_failed"})
        return False
    intended = dict(zip(("adr", "dr", "defy"), PROFILES[mech]))
    m, ok = apply_profile(p, mech)
    gt({"type": "episode_start", "episode": ep_id, "mechanism": mech, "devaddr": da,
        "intended": intended, "measured": m, "state_ok": ok,
        "interval_s": interval, "payload_len": len(PAYLOAD)})
    log("=== EPISODE %d START mech=%s DevAddr=%s ===" % (ep_id, mech, da))
    tainted = not ok
    nxt = time.time()
    for i in range(1, n_uplinks + 1):
        if not _running: break
        r = send_uplink(p)
        m = measure(p)
        viol = (m["defy"] != intended["defy"] or m["adr"] != intended["adr"])
        if viol:
            tainted = True
            log("!! INTEGRITY VIOLATION ep=%d uplink=%d measured=%s intended=%s - re-asserting"
                % (ep_id, i, m, intended))
            gt({"type": "integrity_violation", "episode": ep_id, "mechanism": mech,
                "uplink": i, "intended": intended, "measured": m})
            apply_profile(p, mech)   # volatile flag lost to a reset: re-assert
        gt({"type": "uplink", "episode": ep_id, "mechanism": mech, "uplink": i,
            "devaddr": da, "measured": m, "tx": r, "violation": viol})
        if "-5" in r:
            log("modem lost session mid-episode - ending episode %d early" % ep_id)
            tainted = True
            break
        nxt += interval
        time.sleep(max(0, nxt - time.time()))
    gt({"type": "episode_end", "episode": ep_id, "mechanism": mech,
        "devaddr": da, "uplinks": i, "tainted": tainted})
    log("=== EPISODE %d END mech=%s uplinks=%d tainted=%s ===" % (ep_id, mech, i, tainted))
    return True

def restore_benign(p):
    cmd(p, "AT$ADRDEFY=0"); cmd(p, "AT+ADR=0"); cmd(p, "AT+DR=%d" % BENIGN_DR)
    cmd(p, "AT+CHMASK=%s" % CHMASK)
    # RFPOWER was NOT restored before 2026-08-29, so the parked TX-power index was
    # whatever the server had last commanded -- Run 002 left the node at 0,10 against
    # the 0,0 it started from. That is a silent start-condition drift between runs on a
    # parameter inside the ADR control loop. Conditional on readback (DEC-018): read
    # first, write only on mismatch, never unconditionally.
    cur = val(cmd(p, "AT+RFPOWER?"))
    if cur != BENIGN_RFPOWER:
        cmd(p, "AT+RFPOWER=%s" % BENIGN_RFPOWER)
        log("RESTORE-BENIGN | rfpower %s -> %s" % (cur, BENIGN_RFPOWER))
    m = measure(p)
    log("RESTORE-BENIGN | measured %s" % m)
    gt({"type": "restore_benign", "measured": m})

def main():
    global _running
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", type=int, default=10, help="attack/honest pairs")
    ap.add_argument("--mechanism", choices=["mech_b", "mech_a", "honest"], default="mech_b")
    ap.add_argument("--episodes", type=int, default=None,
                    help="--mechanism honest only: number of honest episodes (DEC-071)")
    ap.add_argument("--uplinks", type=int, default=UPLINKS)
    ap.add_argument("--interval", type=float, default=INTERVAL)
    ap.add_argument("--seed", type=int, default=None, help="RNG seed; recorded in ground truth")
    ap.add_argument("--plan", action="store_true", help="print plan, transmit nothing")
    a = ap.parse_args()

    seed = a.seed if a.seed is not None else int(time.time())
    random.seed(seed)
    plan = []
    if a.mechanism == "honest":
        # DEC-071: honest-only plan. Nothing to randomise -- every episode is the same arm.
        if not a.episodes: ap.error("--mechanism honest requires --episodes N")
        plan = ["honest"] * a.episodes
    else:
        if a.episodes: ap.error("--episodes applies to --mechanism honest only")
        for _ in range(a.pairs):
            pair = [a.mechanism, "honest"]; random.shuffle(pair); plan += pair
    mins = len(plan) * (a.uplinks * a.interval + 25) / 60.0

    if a.plan:
        print("seed=%d  episodes=%d  ~%.0f min" % (seed, len(plan), mins))
        for i, m in enumerate(plan, 1): print("  %2d %s" % (i, m))
        return
    if not os.path.exists(PORT):
        log("PORT ABSENT %s - is Node 2 plugged in?" % PORT); sys.exit(1)

    def stop(*_):
        global _running
        _running = False
        log("signal received - finishing current uplink then restoring baseline")
    signal.signal(signal.SIGINT, stop); signal.signal(signal.SIGTERM, stop)

    p = serial.Serial(PORT, BAUD, timeout=0.3, exclusive=True)
    try:
        cmd(p, "AT"); cmd(p, "AT+DFORMAT=0")
        gtpath = open_run_file()
        log("=== RUN START seed=%d episodes=%d est %.0f min ===" % (seed, len(plan), mins))
        log("ground truth -> %s" % gtpath)
        gt({"type": "run_start", "seed": seed, "plan": plan, "uplinks_per_episode": a.uplinks,
            "mode": "honest_only" if a.mechanism == "honest" else "paired",
            "interval_s": a.interval, "payload_len": len(PAYLOAD), "port": PORT})
        for i, mech in enumerate(plan, 1):
            if not _running: break
            run_episode(p, i, mech, a.uplinks, a.interval)
    except KeyboardInterrupt:
        log("interrupted")
    finally:
        try: restore_benign(p)
        except Exception as e: log("restore failed: %s" % e)
        gt({"type": "run_end"})
        log("=== RUN END ===")
        try: p.close()
        except Exception: pass

if __name__ == "__main__":
    main()
