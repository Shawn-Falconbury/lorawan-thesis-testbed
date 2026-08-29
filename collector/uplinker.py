#!/usr/bin/env python3
"""LoRaWAN baseline uplink driver - MULTI-PORT.

Drives a fixed 8-byte uplink every INTERVAL seconds on every device listed in
DEVICES, one thread per device, each with its own independent reconnect loop so
one dead board cannot stall the others.

Devices differ in AT dialect, not just in port:
  * "lora-modem" (STM32 B-L072Z, hardwario lora-modem 1.1.06) - 19200 baud,
    "+OK=" replies, queries are "AT+X?", uplink is "AT+UTX <len>" then raw bytes.
  * "rui3" (RAK4631, RUI3 3.4.2) - 115200 baud, "OK" replies, queries are
    "AT+X=?", uplink is "AT+SEND=<fport>:<hex>".

History:
  2026-08-21  single-port, STM32 Board #1 only.
  2026-08-29  extended to multi-port. RAK4631-Node2 was found joined but mute:
              its RUI3 build has no on-board periodic send (AT+SENDFREQ is not
              implemented), so it only ever transmitted while a human typed
              AT+SEND at it during the 2026-08-21 bench session. It needs a host
              driver, which is this file.

PAYLOAD PARITY (vault DEC-012): Mechanism B holds DR0, where the US915 app-payload
cap is 11 B minus FOpts (a 2-byte LinkADRAns leaves 9). Payload size is a listed ML
feature, so benign and attack traffic MUST be the same length or any model separates
the classes on length alone and reports a meaningless F1. Every device here sends the
same 8 bytes on the same fPort. Keep in step with adr_abuse.py.

Usage:
  uplinker.py                      drive every enabled device
  uplinker.py --only NAME          drive one device (testing; repeatable)
  uplinker.py --list               print the device table and exit
"""
import argparse
import datetime
import os
import sys
import threading
import time

import serial

INTERVAL = 30.0
PAYLOAD = b"THESIS01"          # 8 bytes - see PAYLOAD PARITY above
FPORT = 2                      # matches the lora-modem fleet default (AT+PORT? -> 2)
LOGFILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uplinker.log")

assert len(PAYLOAD) <= 9, "payload must fit DR0 with a 2-byte LinkADRAns in FOpts"

# ---------------------------------------------------------------------------
# Device table.
#
# "port" MUST be a stable path - a udev symlink or a /dev/serial/by-id path.
# Never a bare ttyACM*/ttyUSB*: the numbering changes on every replug and a
# harness pointed at the wrong board silently mislabels the dataset.
#
# "phase" staggers each device inside the INTERVAL so two nodes do not transmit
# simultaneously. The RAK5146 concentrator cannot receive while transmitting
# (vault DEC-005), and simultaneous uplinks also collide in the air.
#
# "adr": 0 pins the node to a fixed DR (control condition). 1 lets ChirpStack's
# ADR engine converge it, which emits an honest LinkADRReq/Ans convergence burst
# on every fresh session - benign control-plane traffic, which is the scarce
# class (vault DEC-006). These values match each board's current on-device state;
# changing one changes the benign feature distribution, so change it deliberately.
# ---------------------------------------------------------------------------
DEVICES = [
    {
        "name":    "STM32-BL072Z-Node1",
        "role":    "benign baseline / control condition",
        "port":    "/dev/lora-stm32-a",
        "baud":    19200,
        "dialect": "lora-modem",
        "phase":   0.0,
        "adr":     0,
        "dr":      3,
        "chmask":  "00FF00000000000002",   # US915 sub-band 2
        "enabled": True,
    },
    {
        "name":    "RAK4631-Node2",
        "role":    "LoRaWAN 1.0.x cross-version reference",
        "port":    "/dev/serial/by-id/usb-Nordic_Semiconductor_Rak4631_Serial_COM_EBC6D080D89C-if00",
        "baud":    115200,
        "dialect": "rui3",
        "phase":   15.0,
        "adr":     1,
        "dr":      None,                   # ADR owns the DR; do not pin it
        "band":    5,                      # US915
        "mask":    "0002",                 # sub-band 2. AT+BAND alone does NOT set
                                           # this on RUI3 - see vault RAK4631 note.
        "enabled": True,
    },
]

_loglock = threading.Lock()


def log(name, msg):
    line = "%s [%s] %s" % (
        datetime.datetime.now().isoformat(timespec="seconds"), name, msg)
    with _loglock:
        print(line, flush=True)
        try:
            with open(LOGFILE, "a") as f:
                f.write(line + "\n")
        except Exception:
            pass


def read_for(p, win):
    t = time.time()
    b = b""
    while time.time() - t < win:
        n = p.in_waiting
        if n:
            b += p.read(n)
        time.sleep(0.05)
    return b.decode(errors="replace").strip()


# ---------------------------------------------------------------------------
# Dialects. Each returns (joined_bool, detail) from ensure_joined and a raw
# response string from send.
# ---------------------------------------------------------------------------

class LoraModem:
    """hardwario lora-modem on the STM32 B-L072Z. Behaviour here is deliberately
    byte-identical to the 2026-08-21 single-port driver - this node is the thesis
    control condition and its traffic must not change shape."""

    def __init__(self, dev):
        self.dev = dev

    def cmd(self, p, c, win=1.5):
        p.reset_input_buffer()
        p.write((c + "\r\n").encode())
        return read_for(p, win)

    def hello(self, p):
        self.cmd(p, "AT")
        self.cmd(p, "AT+DFORMAT=0")

    def apply_baseline(self, p):
        # An OTAA join resets DR to the US915 region default (DR0/SF10). Re-apply
        # the fixed research baseline so uplinks stay at DR3/SF7.
        d = self.dev
        s_dr = self.cmd(p, "AT+DR=%d" % d["dr"]) if d["dr"] is not None else "skipped"
        s_adr = self.cmd(p, "AT+ADR=%d" % d["adr"])
        s_chm = self.cmd(p, "AT+CHMASK=%s" % d["chmask"])
        rb = "DR=%s ADR=%s CHMASK=%s" % (
            self.cmd(p, "AT+DR?"), self.cmd(p, "AT+ADR?"), self.cmd(p, "AT+CHMASK?"))
        log(d["name"], "baseline applied (set DR=%s ADR=%s CHMASK=%s | readback %s)"
            % (s_dr, s_adr, s_chm, rb))

    def devaddr(self, p):
        r = self.cmd(p, "AT$SESSION?")
        if "1.1.1" in r and "=" in r:
            parts = r.split("=", 1)[1].split(",")
            if len(parts) >= 5:
                return parts[-1].strip()
        return None

    def ensure_joined(self, p):
        d = self.dev
        da = self.devaddr(p)
        if da and da != "00000000":
            self.apply_baseline(p)     # already joined: enforce baseline if DR drifted
            return True, da
        log(d["name"], "not joined - issuing AT+JOIN")
        for i in range(4):
            self.cmd(p, "AT+JOIN", win=8)
            time.sleep(6)
            da = self.devaddr(p)
            if da and da != "00000000":
                log(d["name"], "join OK DevAddr=%s" % da)
                self.apply_baseline(p)  # join resets DR -> re-apply baseline
                return True, da
            log(d["name"], "join retry %d" % (i + 1))
        return False, None

    def send(self, p):
        p.reset_input_buffer()
        p.write(b"AT+UTX %d\r" % len(PAYLOAD))
        time.sleep(0.15)
        p.write(PAYLOAD)
        return read_for(p, 4.0)

    def not_joined(self, resp):
        return "-5" in resp


class RUI3:
    """RAK4631 running RUI3 3.4.2 in LoRaWAN mode (AT+NWM=1)."""

    def __init__(self, dev):
        self.dev = dev

    def cmd(self, p, c, win=1.5):
        p.reset_input_buffer()
        p.write((c + "\r\n").encode())
        return read_for(p, win)

    def hello(self, p):
        self.cmd(p, "AT")

    def _ensure(self, p, key, want):
        """Write a setting ONLY if it already differs.

        AT+BAND re-initialises the region on RUI3 and DESTROYS the LoRaWAN
        session, forcing a fresh OTAA join. A join triggers a fresh ADR
        convergence burst, because control-plane ADR traffic is session-scoped
        (vault DEC-009). An unconditional write here therefore injected a
        convergence burst into the benign baseline on EVERY service restart -
        which is precisely the contamination DEC-009 rejected the "periodic
        rejoin" lever for. Observed live on 2026-08-29: every start logged
        AT_NO_NETWORK_JOINED then +EVT:JOINED on its first send.

        Read first, write only on mismatch, and the session survives a restart.
        """
        want_s = "AT+%s=%s" % (key, want)
        cur = self.cmd(p, "AT+%s=?" % key)
        if want_s in cur:
            return "%s=%s" % (key, want)
        self.cmd(p, want_s)
        return "%s->%s CHANGED" % (key, want)

    def apply_baseline(self, p):
        d = self.dev
        # AT+BAND=5 alone does NOT select US915 sub-band 2 on RUI3 - AT+MASK is
        # required as well, because RUI3 pins the sub-band locally and ignores the
        # CFList. Same one-line mismatch class as the stock global_conf.json trap.
        parts = [self._ensure(p, "BAND", d["band"]),
                 self._ensure(p, "MASK", d["mask"]),
                 self._ensure(p, "ADR", d["adr"]),
                 self._ensure(p, "CFM", 0)]   # unconfirmed fleet-wide, vault DEC-005
        if d["dr"] is not None:
            parts.append(self._ensure(p, "DR", d["dr"]))
        log(d["name"], "baseline verified | %s" % " | ".join(parts))

    def joined(self, p):
        return "AT+NJS=1" in self.cmd(p, "AT+NJS=?")

    def ensure_joined(self, p):
        d = self.dev
        if self.joined(p):
            self.apply_baseline(p)
            return True, "joined"
        log(d["name"], "not joined - issuing AT+JOIN")
        # join=1, auto_join=1, 10 s reattempt, 8 attempts. auto_join=1 matters: with
        # it at 0 this board lost its session on 2026-08-21 and stayed silent for
        # 7.7 days with no error anywhere.
        self.cmd(p, "AT+JOIN=1:1:10:8", win=3)
        for i in range(10):
            time.sleep(5)
            if self.joined(p):
                log(d["name"], "join OK")
                self.apply_baseline(p)
                return True, "joined"
            log(d["name"], "join wait %d" % (i + 1))
        return False, None

    def send(self, p):
        return self.cmd(p, "AT+SEND=%d:%s" % (FPORT, PAYLOAD.hex().upper()), win=4.0)

    def not_joined(self, resp):
        r = resp.upper()
        return "AT_ERROR" in r or "NO_NETWORK" in r


DIALECTS = {"lora-modem": LoraModem, "rui3": RUI3}


def open_port(dev):
    name, port = dev["name"], dev["port"]
    while True:
        if os.path.exists(port):
            try:
                p = serial.Serial(port, dev["baud"], timeout=0.3, exclusive=True)
                log(name, "opened %s" % port)
                return p
            except Exception as e:
                log(name, "open failed: %s" % e)
        else:
            log(name, "port absent (board not connected) - waiting")
        time.sleep(5)


def drive(dev):
    """One device's whole lifecycle. Never raises out - a board that cannot be
    driven must not take the rest of the fleet down with it."""
    name = dev["name"]
    d = DIALECTS[dev["dialect"]](dev)
    if dev["phase"]:
        log(name, "staggering %.0fs to avoid co-transmission" % dev["phase"])
        time.sleep(dev["phase"])
    while True:
        p = None
        try:
            p = open_port(dev)
            d.hello(p)
            ok, detail = d.ensure_joined(p)
            if not ok:
                log(name, "cannot join - reopening in 15s")
                p.close()
                time.sleep(15)
                continue
            log(name, "active (%s)" % detail)
            next_t = time.time()
            while True:
                resp = d.send(p)
                log(name, "TX -> %r" % resp)
                if d.not_joined(resp):
                    log(name, "modem reports not joined - rejoining")
                    ok, _ = d.ensure_joined(p)
                    if not ok:
                        break
                next_t += INTERVAL
                time.sleep(max(0, next_t - time.time()))
        except (serial.SerialException, OSError) as e:
            log(name, "serial error: %s - reopening" % e)
        except Exception as e:                       # never kill the thread
            log(name, "unexpected error: %r - reopening" % e)
        finally:
            try:
                if p:
                    p.close()
            except Exception:
                pass
        time.sleep(3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", action="append", default=None,
                    help="drive only this device name (repeatable)")
    ap.add_argument("--list", action="store_true", help="print device table and exit")
    a = ap.parse_args()

    if a.list:
        for d in DEVICES:
            print("%-22s %-11s enabled=%s phase=%4.0fs adr=%s  %s"
                  % (d["name"], d["dialect"], d["enabled"], d["phase"], d["adr"], d["port"]))
        return

    devs = [d for d in DEVICES if d["enabled"]]
    if a.only:
        devs = [d for d in DEVICES if d["name"] in a.only]
        missing = set(a.only) - {d["name"] for d in devs}
        if missing:
            sys.exit("unknown device(s): %s" % ", ".join(sorted(missing)))
    if not devs:
        sys.exit("no devices selected")

    log("driver", "=== lora-uplinker starting: %d-byte uplink on fPort %d every %ds "
                  "across %d device(s): %s ==="
        % (len(PAYLOAD), FPORT, int(INTERVAL), len(devs),
           ", ".join(d["name"] for d in devs)))

    threads = []
    for d in devs:
        t = threading.Thread(target=drive, args=(d,), name=d["name"], daemon=True)
        t.start()
        threads.append(t)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        log("driver", "interrupted - exiting")


if __name__ == "__main__":
    main()
