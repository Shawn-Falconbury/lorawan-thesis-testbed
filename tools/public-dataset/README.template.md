# LoRaWAN ADR-abuse testbed: Seven-day benign baseline, 60 paired attack and honest episodes, and a 60-episode follow-up run

**Version 1.0.0** · Wesley Shawn Falconbury ([ORCID 0000-0003-0719-0233](https://orcid.org/0000-0003-0719-0233)) · Licence: CC BY 4.0

Network-server telemetry and attack ground truth from a live LoRaWAN v1.1 testbed: real end devices, one real gateway (US915) and a ChirpStack network server, with no simulation. The data supports the study *Detecting Protocol-Defiant Adaptive Data Rate Abuse in LoRaWAN v1.1 at the Network-Server Edge*. The behaviour under study is an enrolled device that keeps the ADR bit set but refuses the network's data-rate commands: it answers each `LinkADRReq` with a NACK and holds a low data rate of its own choosing.

- **Code:** <https://github.com/Shawn-Falconbury/lorawan-thesis-testbed>, release `v1.0.0`. DOI: @CODE_DOI@
- **This data set:** DOI: @DATA_DOI@

## What is here

```
2026-08-30-run-004/     Seven-day benign baseline, eight devices
2026-09-28-run-005/     120 scripted episodes, 60 attack and 60 honest in pairs, with fleet traffic alongside
2026-10-05-run-006/     60 honest-only follow-up episodes, with fleet traffic alongside
phase3/20260929T230858Z-db2461b/           Stored results: main evaluation (runs 004 and 005)
run006-eval/20261005T200856Z-7b4e564/      Stored results: Run 006 evaluation
rules-baseline/20261005T223203Z-9fbd0cc/   Stored results: rule-based baseline (exploratory)
README.md  LICENSE.txt  SHA256SUMS
```

This is the layout the code expects under `~/thesis-data/`.

## Run exports

Each run directory is an export of four InfluxDB measurements over a fixed time window, as gzip-compressed CSV in InfluxDB's long format: one row per field value, with `_time`, `_measurement`, `_field`, `_value` and the tag columns. `MANIFEST.json` gives the window, the row count and the sha256 of every file. `SHA256SUMS` repeats the hashes.

| Run | Window (UTC) |
|---|---|
| 004 | 2026-08-30 21:15:00 to 2026-09-06 21:15:00 |
| 005 | 2026-09-24 21:06:00 to 2026-09-28 16:14:19 |
| 006 | 2026-10-03 16:15:00 to 2026-10-05 15:11:00 |

@RUN_TABLE@

| Measurement | A record is | Tags | Fields |
|---|---|---|---|
| `adr_uplink` | one uplink frame | `dev_eui` | `ack`, `adr`, `adr_ack_req`, `bw_hz`, `channel`, `fcnt`, `fopts_len`, `fport`, `freq_hz`, `linkadr_count`, `mac_count`, `mtype`, `phy_len`, `sf`, `ts_src` |
| `adr_downlink` | one downlink frame | `dev_eui` | `ack`, `adr`, `bw_hz`, `channel`, `fcnt`, `fopts_len`, `fpending`, `fport`, `freq_hz`, `linkadr_count`, `mac_count`, `mtype`, `phy_len`, `sf`, `ts_src` |
| `adr_control` | one decoded `LinkADRReq` or `LinkADRAns` | `dev_eui`, `cmd` | `chmask`, `chmask_ack`, `commanded_dr`, `commanded_txpower`, `datarate_ack`, `fcnt`, `nack`, `nbtrans`, `power_ack`, `status` |
| `network_stats` | radio metadata for one uplink | `device_eui`, `device_name`, `gateway_id` | `f_port`, `frame_counter`, `rssi`, `snr`, `spreading_factor` |

### Ground truth (runs 005 and 006)

`groundtruth__run-*.jsonl` is the episode driver's own record, one JSON object per line: `run_start`, then for each episode an `episode_start`, its `uplink` records and an `episode_end`, then `restore_benign` and `run_end`. Every episode is 90 uplinks at a 30-second interval. `mechanism` is `mech_b` for an attack episode and `honest` otherwise. The record format is documented in `collector/GROUNDTRUTH_SCHEMA.md` in the code repository. `groundtruth__driver.log` is the driver's console log.

| Run | Episodes | Attack (`mech_b`) | Honest |
|---|---:|---:|---:|
| 005 | 120 | 60 | 60 |
| 006 | 60 | 0 | 60 |

## What was changed for publication

The files here are the original exports with three kinds of value replaced. Nothing else differs: timestamps, counters, radio values, row order and row counts are the originals.

| What | Replaced with |
|---|---|
| Device EUIs | The placeholders in `pipeline/roster.sample.py` in the code repository, one to one and the same in every run (table below) |
| Gateway EUI | `0000de00000000a0` |
| Home directory paths in the ground-truth logs and manifests | `~` |

| Device name (unchanged) | Placeholder EUI |
|---|---|
| `STM32-BL072Z-Node1` | `0000de0000000000` |
| `STM32-BL072Z-Node2` | `0000de0000000001` |
| `RAK4631-Node2` | `0000de0000000002` |
| `RAK4631-Node3` | `0000de0000000003` |
| `T1000A-Node1` | `0000de0000000004` |
| `HELTEC-V3-Node1` | `0000de0000000005` |
| `HELTEC-V3-Node2` | `0000de0000000006` |
| `LILYGO-T3v16-Node2` | `0000de0000000007` |
| `LILYGO-T3v16-Node1` | `0000de0000000008` |

DevAddr values in the ground truth are the originals. A DevAddr is a session address assigned at join, and every episode has its own.

In the stored result sets, files rewritten for the same reason: @REKEYED@. Every other result file is a byte-for-byte copy.

### Rows with the all-zero device EUI

`adr_uplink` holds a small number of frames under the device EUI `0000000000000000`. They are duplicate records that are present in the original exports, and they are kept unchanged so that every row count matches the original.

@ZERO_TABLE@

## Hashes and reproduction

The stored results record the dataset hash of the original exports. That hash covers device EUIs, so this public copy rebuilds to a different one.

| Copy | `dataset_sha256` |
|---|---|
| Original exports (the value inside the stored results) | `ebe5d4bebce76808ae521dec9b301f6da8b6d030a6d77c6bcb466779eb565c72` |
| This public copy | `8b839c30d0514a2001a5138ca4c60fd0c93f24737312419c9c2278fea3471ad9` |

Checked on this public copy before publication, with the code at release `v1.0.0`:

- The feature rows are identical to those built from the original exports.
- The main evaluation reproduces all 33,696 stored window scores exactly.
- The Run 006 evaluation reproduces all 34,128 stored window scores and the same verdict.
- The rule-based baseline reproduces the stored results.

Three things to know when you rerun the code:

- Release `v1.0.0`, the one the paper cites, accepts only the original hash in `evaluate_run006.py` and `baseline_rules.py`. Release `v1.0.1` accepts both.
- The manifest hashes recorded inside the stored results (`provenance.exports`, `run006_manifest_sha256`) are those of the original manifests. The manifests here differ, because they list the hashes of the public files.
- Copy `pipeline/roster.sample.py` to `pipeline/roster.py`. Its placeholders are the device EUIs used here.

### Commit IDs in the result directories

The result directory names and `provenance.commit` carry the commit IDs that were current when each evaluation ran. The repository's history was rewritten before publication to remove hardware identifiers, so the public IDs differ. The repository ships the full map.

| ID in the stored results | Public ID |
|---|---|
| `db2461b` | `f9c11da` |
| `7b4e564` | `08d1bdf` |
| `9fbd0cc` | `9a814c6` |

## Not included

The gateway's raw packet log, device keys and firmware secrets, and the benchmark timing files are not part of this data set. Figures are produced by the code.

## How to cite

Falconbury, W. S. (2026). *LoRaWAN ADR-abuse testbed: Seven-day benign baseline, 60 paired attack and honest episodes, and a 60-episode follow-up run* (Version 1.0.0) [Data set]. Zenodo. https://doi.org/@DATA_DOI@

## Licence

The data is released under the Creative Commons Attribution 4.0 International licence (CC BY 4.0); see `LICENSE.txt`. The code in the repository is under the MIT licence.
