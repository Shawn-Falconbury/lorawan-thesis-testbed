# LoRaWAN Thesis Testbed

Code for a master's thesis research project: **machine-learning detection of Adaptive
Data Rate (ADR)
abuse on live LoRaWAN hardware**.

The testbed runs real end nodes against a real gateway and network server - no
simulation - and records the uplink metadata and the MAC-layer ADR control-plane
exchanges that the detectors learn from. The attack under study, *Mechanism B*, is
an enrolled device that keeps the ADR bit set but refuses the network's data-rate
commands, answering every `LinkADRReq` with a NACK while holding its own
self-selected low data rate.

> **Responsible use.** This repository contains attack code. It is published for
> reproducibility of the thesis results. Run it only against devices and networks
> you own or are explicitly authorized to test. The attack behaviour is off by
> default and does not survive a power cycle (see *Experimental design*).

## Layout

```
collector/                 Lab-side drivers and the data collector (Python)
  uplinker.py              Benign baseline traffic: fixed 8-byte uplink, every node
  adr_abuse.py             Episode driver for the attacker node - writes ground truth
  adr_control_collector.py Tails ChirpStack frame logs, decodes MAC commands -> InfluxDB
  GROUNDTRUTH_SCHEMA.md    Ground-truth record format (+ a sample record)
pipeline/                  Feature extraction and evaluation
  influx.py  frozen.py     Data access: live InfluxDB, or checksummed run exports
  exclusions.py            Excluded nodes and time ranges, as code
  groundtruth.py  join.py  Measured attack state joined to uplinks, with guards
  windows.py  features.py  Device-time-window builder and feature families
  folds.py                 Pre-registered cross-validation folds (+ committed JSON)
  evaluate.py              Phase 3 evaluation harness, pre-registration gated
  evaluate_run006.py       Benign-stuck-at-DR0 comparator (Run 006)
  roster.sample.py         Device roster template (real roster is untracked)
notebooks/                 Feature extraction and evaluation/figures notebooks
firmware/                  End-node firmware (PlatformIO)
  lilygo-t3v16/            LILYGO T3 v1.6 (ESP32 + SX127x, RadioLib, LoRaWAN 1.1)
  heltec-v3/               Heltec WiFi LoRa 32 V3 (ESP32-S3 + SX1262, RadioLib)
  mkrwan-1310/             Arduino MKR WAN 1310
gateway/lr1302/            Spare LR1302 gateway config template and reset script
udev/                      Stable device-naming rules (template)
tools/                     Pre-push secrets gate, firmware build and recovery helpers
ENVIRONMENT.md             Frozen analysis environment: provenance and validation
requirements.txt           Lockfile - the single authority on library versions
validate_env.py            Environment validation script
```

The attacker firmware (STM32 B-L072Z-LRWAN1) lives in separate forks, because it
carries upstream history and a submodule:

- [`Shawn-Falconbury/lora-modem`](https://github.com/Shawn-Falconbury/lora-modem),
  branch `adr-abuse-mechB` - fork of `hardwario/lora-modem`
- [`Shawn-Falconbury/LoRaMac-node`](https://github.com/Shawn-Falconbury/LoRaMac-node),
  branch `adr-abuse-mechB` - fork of `janakj/LoRaMac-node`; the stack submodule
  carrying the Mechanism B change

`tools/build-stm32-fw.sh` clones the fork and refuses to build unless the
submodule actually contains the Mechanism B code.

## Experimental design

One STM32 node is the designated attacker; the rest of the fleet generates benign
baseline traffic. `collector/adr_abuse.py` drives the attacker in **paired
episodes** - an attack episode and an honest episode on the same board, in
randomised order within each pair - so the comparison isolates the attack
behaviour from the board and its radio path.

| Mode | ADR | Defiance | Behaviour |
|---|---|---|---|
| `honest` | on | off | Network commands the data rate up; the node complies |
| `mech_b` | on | **on** | Node NACKs `LinkADRReq` and holds its self-selected DR0 |
| `mech_a` | off | - | Data-plane variant: self-selected DR0 at max power. Retained in the driver, outside the thesis scope |

Defiance is a volatile firmware flag, armed at runtime over the AT interface and
off by default. The same binary is both the benign and the malicious node, and a
power cycle always returns it to benign behaviour, so an interrupted run cannot
contaminate later baseline capture.

Ground truth is what the modem **reports** for each uplink, not what the driver
intended: the driver reads the flag back and records the measured state.

All fleet nodes send the same 8-byte payload on fPort 2, so no model can separate
the classes on payload length alone.

## Analysis

The pipeline computes every reported figure from **checksummed run exports**, never
from the live database (`pipeline/frozen.py`). The cross-validation folds and the
evaluation settings were committed before any model was fit. The harnesses refuse
to run on an unratified configuration, a dirty working tree, or a pinned input
whose hash no longer matches.

Three one-class detectors are evaluated: Isolation Forest, One-Class SVM and a
shallow autoencoder.

**Data is not in this repository.** Ground-truth files and run exports live in
dated, checksummed run directories outside the repo. The repo keeps the schema
and one sample record.

### Public data set

The run exports and stored results behind the reported figures are published as
*LoRaWAN ADR-abuse testbed: Seven-day benign baseline, 60 paired attack and honest
episodes, and a 60-episode follow-up run* (CC BY 4.0):
<https://doi.org/10.5281/zenodo.25539587>.

To reproduce the results from it, unpack the data set so that its run directories
sit under `~/thesis-data/`, copy `pipeline/roster.sample.py` to `pipeline/roster.py`,
and run the harnesses. Device and gateway EUIs in the public copy are placeholders,
so it rebuilds to its own dataset hash. From release `v1.0.1` the harnesses accept
that hash as well as the original. The script that built the public copy is in
`tools/public-dataset/`.

The results paper and the stored result directories cite commit IDs from before
publication. [`COMMIT_MAP.md`](COMMIT_MAP.md) maps each one to its ID here.

### Environment

The analysis runs on Python 3.13 in a frozen virtualenv. `requirements.txt` is
the complete lockfile and the only authority on versions; `ENVIRONMENT.md`
records its provenance and checksum.

```bash
python3 -m venv ~/thesis-env
~/thesis-env/bin/pip install -r requirements.txt
~/thesis-env/bin/python validate_env.py
```

## Network context

Nodes join a **ChirpStack v4** network server (US915, sub-band 2) through a
RAK5146 concentrator gateway. The collector reads ChirpStack's per-device Redis
frame-log streams, where MAC commands are logged decrypted, and writes to
InfluxDB 2.x.

## Hardware setup

Serial device numbers are assigned in plug order and change on every replug, so
the drivers use stable udev symlinks instead (`/dev/lora-stm32-a`, and so on).

```bash
cp udev/70-lorawan-nodes.rules.example /tmp/70-lorawan-nodes.rules
# replace each REPLACE_WITH placeholder with your own device serial, found via:
#   udevadm info -q property -n /dev/ttyACM0 | grep ID_SERIAL_SHORT
sudo cp /tmp/70-lorawan-nodes.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=tty --action=change
```

The rules set `MODE=0660 GROUP=dialout`, so a non-root account in `dialout` can
open the ports.

The MKR WAN 1310 environment uses a locally built ARM toolchain, referenced
through an environment variable:

```bash
export ARM_TOOLCHAIN_DIR=/path/to/your/arm-toolchain
```

## Secrets and identifiers

**No key material or device identifiers are tracked in this repository.** Each
has an untracked home and a committed template:

| Untracked file | Holds | Template |
|---|---|---|
| `firmware/<board>/src/secrets.h` | OTAA credentials for one node | `secrets.h.example` |
| `pipeline/roster.py` | Fleet DevEUIs | `roster.sample.py` |
| `tools/lab-serials.txt` | Lab hardware serials, one per line | - |
| `tools/lab-gateway-euis.txt` | Gateway EUIs, one per line | - |

```bash
cp firmware/lilygo-t3v16/src/secrets.h.example firmware/lilygo-t3v16/src/secrets.h
cp pipeline/roster.sample.py pipeline/roster.py
```

Run the gate after `git add` and before every push:

```bash
tools/check-secrets.sh    # 0 = clean, 1 = something must be removed, 2 = a check could not run
```

It matches secret **values**, not variable names, and treats a check that cannot
run (exit 2) as a failure, never a pass.

## Licence and citation

Code is released under the [MIT Licence](LICENSE). To cite this software, use
GitHub's *Cite this repository* button, which reads [`CITATION.cff`](CITATION.cff).

Author: Wesley Shawn Falconbury -
ORCID [0000-0003-0719-0233](https://orcid.org/0000-0003-0719-0233)

## Acknowledgment

Parts of the code, documentation and release tooling in this repository were written
with the assistance of Claude (Anthropic). The author designed the experiments,
reviewed and tested all code, and is responsible for its content.
