#!/usr/bin/env python3
"""ADR-abuse attack driver - Mechanism A (greedy self-selection).
STM32 B-L072Z Node 2 (designated ADR-abuse attacker, genuine LoRaWAN 1.1).

Forces the node OUT of network ADR (ADR bit off) and self-selects the slowest
legal US915 uplink data rate, DR0 = SF10/BW125, at maximum TX power. The node's
link to the gateway is excellent (SNR ~13 dB, RSSI ~-27 dBm -> honest ADR would
place it at SF7/DR3), so the resulting uplink metadata shows a LOW data rate paired
with a HIGH-quality link and ~8x the SF7 time-on-air. That data-rate / link-quality
contradiction is the ADR-abuse anomaly the detector must catch.

Runs for a bounded window then restores the benign baseline (DR3/SF7) so attack
windows can be interspersed with normal traffic. Window start/stop are logged with
ISO timestamps for ground-truth labelling. Drives Node 2 ONLY (bound to its ST-Link
by-id path); the benign fleet is untouched.

Usage:
  adr_abuse.py --test                        one greedy uplink, then restore baseline
  adr_abuse.py --duration 3600               greedy for 1 h, then restore baseline
  adr_abuse.py --duration 3600 --no-restore  leave node greedy on exit
"""
import serial, time, os, sys, datetime, argparse

PORT      = "/dev/lora-stm32-b"   # udev symlink -- see udev/70-lorawan-nodes.rules.example
BAUD      = 19200
INTERVAL  = 30.0
PAYLOAD   = b"GREEDY"              # 6 bytes; fits DR0/SF10 (US915 DR0 app-payload cap = 11 B)
CHMASK    = "00FF00000000000002"  # US915 sub-band 2
GREEDY_DR = 0                     # SF10/BW125 - slowest US915 uplink, max time-on-air
BENIGN_DR = 3                     # SF7/BW125  - fleet baseline
LOGFILE   = os.path.join(os.path.dirname(os.path.abspath(__file__)), "adr_abuse.log")
assert len(PAYLOAD) <= 11

def log(msg):
    line = "%s %s" % (datetime.datetime.now().isoformat(timespec="seconds"), msg)
    print(line, flush=True)
    try:
        with open(LOGFILE, "a") as f: f.write(line + "\n")
    except Exception: pass

def cmd(p, c, win=1.5):
    p.reset_input_buffer(); p.write((c + "\r\n").encode())
    t = time.time(); b = b""
    while time.time() - t < win:
        n = p.in_waiting
        if n: b += p.read(n)
        time.sleep(0.05)
    return b.decode(errors="replace").strip()

def devaddr(p):
    r = cmd(p, "AT$SESSION?")
    if "1.1.1" in r and "=" in r:
        parts = r.split("=", 1)[1].split(",")
        if len(parts) >= 5: return parts[-1].strip()
    return None

def apply_profile(p, dr, tag):
    a = cmd(p, "AT+ADR=0")
    d = cmd(p, "AT+DR=%d" % dr)
    w = cmd(p, "AT+RFPOWER=0,0")   # index 0 = max EIRP (best-effort; already max by default)
    c = cmd(p, "AT+CHMASK=%s" % CHMASK)
    rb = "DR=%s ADR=%s PWR=%s" % (cmd(p, "AT+DR?"), cmd(p, "AT+ADR?"), cmd(p, "AT+RFPOWER?"))
    log("%s: set ADR=%s DR=%s PWR=%s CHMASK=%s | readback %s" % (tag, a, d, w, c, rb))

def ensure_joined(p):
    da = devaddr(p)
    if da and da != "00000000": return da
    log("not joined - issuing AT+JOIN")
    for i in range(4):
        cmd(p, "AT+JOIN", win=8); time.sleep(6)
        da = devaddr(p)
        if da and da != "00000000":
            log("join OK DevAddr=%s" % da); return da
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

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--duration", type=float, default=3600.0, help="attack window seconds")
    ap.add_argument("--interval", type=float, default=INTERVAL)
    ap.add_argument("--test", action="store_true", help="single greedy uplink then restore")
    ap.add_argument("--no-restore", action="store_true", help="leave node greedy on exit")
    a = ap.parse_args()
    if not os.path.exists(PORT):
        log("PORT ABSENT %s - is Node 2 plugged in?" % PORT); sys.exit(1)
    p = serial.Serial(PORT, BAUD, timeout=0.3, exclusive=True)
    try:
        cmd(p, "AT"); cmd(p, "AT+DFORMAT=0")
        da = ensure_joined(p)
        if not da:
            log("cannot join - abort"); return
        log("=== ATTACK WINDOW START (Mechanism A greedy self-selection) DevAddr=%s ===" % da)
        apply_profile(p, GREEDY_DR, "GREEDY")
        if a.test:
            log("TEST UTX -> %r" % send_uplink(p))
        else:
            end = time.time() + a.duration; nxt = time.time()
            while time.time() < end:
                r = send_uplink(p); log("UTX -> %r" % r)
                if "-5" in r:
                    log("modem not joined - rejoining")
                    if not ensure_joined(p): break
                    apply_profile(p, GREEDY_DR, "GREEDY(re)")
                nxt += a.interval; time.sleep(max(0, min(nxt, end) - time.time()))
    except KeyboardInterrupt:
        log("interrupted")
    finally:
        try:
            if not a.no_restore:
                apply_profile(p, BENIGN_DR, "RESTORE-BENIGN")
                log("=== ATTACK WINDOW END - baseline restored (DR3/SF7) ===")
            else:
                log("=== ATTACK WINDOW END - node LEFT GREEDY (--no-restore) ===")
        except Exception: pass
        try: p.close()
        except Exception: pass

if __name__ == "__main__":
    main()
