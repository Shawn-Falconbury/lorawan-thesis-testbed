# LoRaWAN Thesis Testbed

Experimental code for a Master's thesis in Information Technology (Network Design
and Security) on **LoRaWAN security and ML-based anomaly detection**.

The testbed pairs a benign traffic baseline against a set of attack mechanisms so
that detector performance can be measured against a known ground truth.

## Layout

```
collector/                Host-side drivers (Python, runs on the control Pi)
  uplinker.py             Benign LoRaWAN 1.1 baseline generator  -- CONTROL condition
  adr_abuse.py            ADR-abuse attack harness               -- TREATMENT condition
firmware/
  lilygo-t3v16/           LILYGO T3 v1.6   (ESP32 + SX127x, RadioLib, LoRaWAN 1.1)
  heltec-v3/              Heltec WiFi LoRa 32 V3 (ESP32-S3 + SX1262, RadioLib, 1.1)
  mkrwan-1310/            Arduino MKR WAN 1310 (factory DevEUI)
```

STM32 B-L072Z-LRWAN1 firmware lives in a **separate repository**, a fork of
`hardwario/lora-modem`, because it carries upstream history and a submodule.
That is where the Mechanism B ADR-abuse implementation lives.

## Experimental conditions

**Control** — `collector/uplinker.py` drives an STM32 B-L072Z node over its
ST-Link virtual COM port, emitting a fixed 12-byte payload every 30 s. It
re-applies the research baseline (DR3, ADR off, US915 sub-band 2) after every
successful join, because an OTAA join resets the data rate to the US915 region
default of DR0/SF10. Without that re-application the baseline silently drifts.

**Treatment** — two ADR-abuse variants:

- *Data-plane* — `collector/adr_abuse.py`, host-side.
- *Control-plane (Mechanism B)* — firmware-side, in the STM32 fork. A volatile
  `g_adr_defy` flag makes the node clear the DataRateACK bit in its `LinkADRAns`
  so the answer is a NACK, and decline the network-commanded DR/TxPower, holding
  its self-selected SF10. Armed at runtime over AT with `$ADRDEFY=1`.

  It is deliberately volatile and defaults to off: the same binary is both the
  benign and the malicious node, and a power cycle guarantees a return to benign
  behaviour so an interrupted run cannot contaminate later baseline capture.

## Secrets

**No OTAA key material is tracked in this repository.** Each firmware project
expects an untracked `src/secrets.h`:

```bash
cd firmware/lilygo-t3v16
cp src/secrets.h.example src/secrets.h    # then fill in this node's credentials
```

Two physical nodes of each board type are used. Their credentials are kept in an
untracked `firmware/<board>/secrets/` directory; switching which node a build
targets is:

```bash
cp secrets/node1.h src/secrets.h          # or node2.h
```

`.gitignore` blocks `**/secrets.h`, `**/secrets/`, and `keys*.txt`. Verify before
any push:

```bash
git ls-files | xargs grep -lE 'nwkKey\[\]\s*=\s*\{\s*0x|devEUI\s*=\s*0x[0-9A-Fa-f]{16}'
```

That command should print nothing.

## Network context

Nodes join a **ChirpStack v4** network server (US915, sub-band 2) via a RAK5146
concentrator gateway. Captured uplinks feed the ML anomaly-detection analysis.
Host-side drivers address nodes through stable `/dev/lora-*` udev symlinks rather
than `ttyACM*`, which renumbers on every replug.

## Requirements

- **Host**: Python 3.13, `pyserial`. `collector/venv/` is created locally and is
  not tracked.
- **Firmware**: PlatformIO; RadioLib for the ESP32 boards.
