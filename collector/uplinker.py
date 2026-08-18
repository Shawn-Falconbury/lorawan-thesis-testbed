#!/usr/bin/env python3
"""LoRaWAN baseline uplink driver - STM32 B-L072Z Board #1 (benign 1.1 node).
Issues a fixed 12-byte uplink every 30 s via AT+UTX. Bound to Board #1's
ST-Link by-id path so it never touches a different board on the same host.
Re-applies the research baseline (DR3 / ADR off / sub-band 2) after any
successful join, because an OTAA join resets the data rate to the US915
region default (DR0/SF10)."""
import serial, time, os, datetime

PORT = "/dev/lora-stm32-a"       # udev symlink -- see udev/70-lorawan-nodes.rules.example
BAUD = 19200
INTERVAL = 30.0
PAYLOAD = b"THESIS-BASE1"          # 12 bytes, fixed
CHMASK = "00FF00000000000002"      # US915 sub-band 2
LOGFILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uplinker.log")
assert len(PAYLOAD) == 12

def log(msg):
    line = "%s %s" % (datetime.datetime.now().isoformat(timespec="seconds"), msg)
    print(line, flush=True)
    try:
        with open(LOGFILE, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass

def open_port():
    while True:
        if os.path.exists(PORT):
            try:
                p = serial.Serial(PORT, BAUD, timeout=0.3, exclusive=True)
                log("opened %s" % PORT)
                return p
            except Exception as e:
                log("open failed: %s" % e)
        else:
            log("port absent (Board #1 not connected) - waiting")
        time.sleep(5)

def cmd(p, c, win=1.5):
    p.reset_input_buffer(); p.write((c + "\r\n").encode())
    t = time.time(); b = b""
    while time.time() - t < win:
        n = p.in_waiting
        if n: b += p.read(n)
        time.sleep(0.05)
    return b.decode(errors="replace").strip()

def apply_baseline(p):
    # An OTAA join resets DR to the US915 region default (DR0/SF10). Re-apply the
    # fixed research baseline so uplinks stay at DR3/SF7 (12-byte payloads need
    # >= DR1, and SF7 consistency is required by the ML feature set).
    s_dr  = cmd(p, "AT+DR=3")
    s_adr = cmd(p, "AT+ADR=0")
    s_chm = cmd(p, "AT+CHMASK=%s" % CHMASK)
    rb = "DR=%s ADR=%s CHMASK=%s" % (cmd(p, "AT+DR?"), cmd(p, "AT+ADR?"), cmd(p, "AT+CHMASK?"))
    log("baseline applied (set DR3=%s ADR0=%s CHMASK=%s | readback %s)" % (s_dr, s_adr, s_chm, rb))

def devaddr(p):
    r = cmd(p, "AT$SESSION?")
    if "1.1.1" in r and "=" in r:
        parts = r.split("=", 1)[1].split(",")
        if len(parts) >= 5:
            return parts[-1].strip()
    return None

def ensure_joined(p):
    da = devaddr(p)
    if da and da != "00000000":
        apply_baseline(p)              # already joined: enforce baseline in case DR drifted
        return da
    log("not joined - issuing AT+JOIN")
    for i in range(4):
        cmd(p, "AT+JOIN", win=8)
        time.sleep(6)
        da = devaddr(p)
        if da and da != "00000000":
            log("join OK DevAddr=%s" % da)
            apply_baseline(p)          # join resets DR -> re-apply baseline
            return da
        log("join retry %d" % (i + 1))
    return None

def send_uplink(p):
    p.reset_input_buffer()
    p.write(b"AT+UTX %d\r" % len(PAYLOAD))
    time.sleep(0.15)
    p.write(PAYLOAD)
    t = time.time(); b = b""
    while time.time() - t < 4.0:
        n = p.in_waiting
        if n: b += p.read(n)
        time.sleep(0.05)
    return b.decode(errors="replace").strip()

def main():
    log("=== lora-uplinker starting: %d-byte uplink every %ds ===" % (len(PAYLOAD), int(INTERVAL)))
    while True:
        p = open_port()
        try:
            cmd(p, "AT")
            cmd(p, "AT+DFORMAT=0")
            da = ensure_joined(p)
            if not da:
                log("cannot join - reopening in 15s")
                p.close(); time.sleep(15); continue
            log("active on DevAddr=%s" % da)
            next_t = time.time()
            while True:
                resp = send_uplink(p)
                log("UTX -> %r" % resp)
                if "-5" in resp:
                    log("modem not joined - rejoining")
                    if not ensure_joined(p):
                        break
                next_t += INTERVAL
                time.sleep(max(0, next_t - time.time()))
        except (serial.SerialException, OSError) as e:
            log("serial error: %s - reopening" % e)
        finally:
            try: p.close()
            except Exception: pass
        time.sleep(3)

if __name__ == "__main__":
    main()
