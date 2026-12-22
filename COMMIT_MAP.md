# Commit map

This repository's history was rewritten before publication to remove hardware
identifiers. The last rewrite came after the results paper was written. It replaced one
identifier in one example file and changed commit IDs. Authors, dates, messages and
every other file are the same.

The results paper, the stored result files and their directory names cite the IDs from
before the rewrite. Use this table to find the same commit here.

- The paper cites **`0a44177`**. That commit is **`48060fa`** here, tagged `v1.0.0`.
- The two trees differ in one line: a placeholder value in
  `gateway/lr1302/global_conf.json.example`.
- The main result directory is named `20260929T230858Z-db2461b`. `db2461b` is a still
  older ID of the commit listed below as `b64f2b3` / `f9c11da`.

| Date | ID cited in the paper and results | ID in this repository | Subject |
|---|---|---|---|
| 2026-08-17 | `c4b3500` | `c4b3500` (unchanged) | Initial commit: LoRaWAN baseline uplink driver and ADR-abuse harness |
| 2026-08-17 | `2c2c8c0` | `2c2c8c0` (unchanged) | Restructure as lorawan-thesis-testbed monorepo |
| 2026-08-17 | `3cb8db0` | `3cb8db0` (unchanged) | Remove hardware serials and absolute paths from tracked source |
| 2026-08-17 | `5a98a1f` | `5a98a1f` (unchanged) | Add RAK recovery and STM32 build tooling |
| 2026-08-19 | `b467c44` | `cdbac84` | Add LR1302 spare-gateway reset script and US915 sub-band 2 config |
| 2026-08-21 | `4687780` | `21ca8a2` | Freeze thesis-env: lockfile, provenance and validation |
| 2026-08-29 | `6fa959a` | `2d07687` | Scrub absolute home path from ENVIRONMENT.md provenance table |
| 2026-08-29 | `ab4edad` | `43e48a6` | Widen backup ignore pattern to *.bak* (DEC-014) |
| 2026-08-29 | `2d13e4f` | `5c68dd6` | Multi-port uplinker and episode-driver rewrite (DEC-010, DEC-012, DEC-018) |
| 2026-08-29 | `d4d0daf` | `d8f3def` | Move ground-truth data out of the repo; add schema and sample record |
| 2026-08-29 | `74a91db` | `4c6e318` | collector: persist ADRACKReq and bare downlinks (DEC-026/DEC-027) |
| 2026-08-29 | `647f99e` | `8c4b5db` | adr_abuse: record rfpower per uplink and restore it on exit |
| 2026-08-29 | `ff63229` | `bf8f794` | adr_abuse: one ground-truth file per run |
| 2026-08-29 | `7e9fc1b` | `2ae74c4` | pipeline: exclusions, guarded join, labels; harden the DevEUI gate |
| 2026-08-30 | `508167c` | `35a4b99` | pipeline: InfluxDB query layer; adr_control loses one LinkADRReq per multi-command downlink |
| 2026-08-30 | `78901df` | `f156821` | influx: take STM32_NODE2 from the roster, not a hardcoded DevEUI |
| 2026-08-30 | `6ec631a` | `a784d9e` | pipeline: window builder, ground-truth join, G2 sweep |
| 2026-08-30 | `d5ac7d5` | `3531103` | windows: retire txpower_delta, scope the TX-power family, add a model-feature allowlist |
| 2026-08-30 | `3d0a32e` | `fd7472a` | bench block: four-board reflash to 8 B on fPort 2; ADR on matched siblings; close E-009 |
| 2026-08-30 | `e93df0d` | `2d2c38d` | pipeline: LILYGO node numbering to 1-based, matching ChirpStack |
| 2026-08-30 | `2421e1e` | `f23ecd2` | exclusions: E-012 T1000A retired, E-013 RAK4631-Node3 pending reflash (DEC-039) |
| 2026-08-30 | `0e4ecc7` | `1b5eca4` | collector: record radio metadata and stamp points at gateway reception (DEC-040) |
| 2026-08-30 | `8240cb6` | `0c07bd6` | influx: radio fields are OPTIONAL, not expected; register E-014 rejoin drill |
| 2026-08-30 | `2da56b3` | `0aa00e4` | exclusions: close E-014 from the observed end of the rejoin drill (DEC-043) |
| 2026-09-24 | `2630f4f` | `f4dc126` | exclusions: register E-015 Phase 2 run, start set, end OPEN (DEC-048) |
| 2026-09-29 | `94b23ba` | `ee4193d` | exclusions: close E-015 from the Run 005 run_end record (DEC-048) |
| 2026-09-29 | `286b43b` | `f8fb5c3` | influx: a 16-bit f_cnt wrap continues the session; unexplained decreases raise (DEC-056) |
| 2026-09-29 | `fe741c5` | `0f94ab4` | folds: pre-register the Phase 3 cross-validation table before any fit (DEC-056) |
| 2026-09-29 | `c850f50` | `5ebf039` | pipeline: read the frozen run exports; ground-truth join names lost frames (DEC-056) |
| 2026-09-29 | `8cb92e2` | `243867e` | windows: a final window is partial only if data stops > 1.5 cadences short (DEC-057) |
| 2026-09-29 | `166d004` | `6314869` | features: assemble the 2.2 uplink-metadata family; split MODEL_FEATURES into families (DEC-058) |
| 2026-09-29 | `d31284e` | `22a7e9d` | windows: label-free baseline build; genuine session starts; Class A attribution; frame-identity join guard (DEC-060) |
| 2026-09-29 | `888037b` | `21980e4` | features: drop secs_since_session_start from the model; keep session_start_in_window (DEC-061) |
| 2026-09-29 | `b5dc75d` | `4491865` | join, features: compare frame counters modulo 2^16 -- the writers differ in width (DEC-062) |
| 2026-09-29 | `31e488c` | `436d3bb` | evaluate: Phase 3 harness with a pre-registration gate (T-0128 step 5) |
| 2026-09-29 | `b64f2b3` | `f9c11da` | evaluate: PREREG ratified as DEC-063 -- the only change is the ratification pointer |
| 2026-09-29 | `03557ba` | `96c8bda` | notebooks: feature extraction and evaluation/figures, executed (T-0128 step 7) |
| 2026-09-29 | `a4294df` | `08020e1` | tools/pi4_bench: offline Pi 4-class portability benchmark (Analysis Plan deliverable) |
| 2026-09-29 | `699742c` | `63db3d6` | tools/pi4_bench: portable shebang (check-secrets gate: absolute home path) |
| 2026-09-29 | `f8c7bc5` | `5882652` | tools/tx_duty.py: gateway TX duty cycle derived from the frozen exports (T-0130) |
| 2026-09-29 | `876d117` | `a96cda5` | tools/check-citations.py: citation gate for thesis drafts (T-0067) |
| 2026-10-03 | `d54b4ce` | `99210fe` | Run 006 (DEC-071): honest-only driver mode and E-016 |
| 2026-10-03 | `4984b84` | `3a001ca` | evaluate_run006.py: Run 006 evaluation, PREREG_RUN006 ratified (DEC-073) |
| 2026-10-03 | `a27460f` | `e0290d8` | check-secrets: hardware serials matched by value from an untracked list (DEC-074) |
| 2026-10-03 | `3352902` | `1d466dc` | check-secrets: a check that cannot run exits 2, never 0 (DEC-074 follow-up) |
| 2026-10-03 | `45ea36d` | `dfbb933` | Add MIT licence and CITATION.cff |
| 2026-10-03 | `eadd20e` | `f0615b2` | README: bring up to date for publication |
| 2026-10-04 | `448aa97` | `4777d32` | gateway/lr1302: lora-pkt-fwd systemd unit as an example (warm spare, stays disabled) |
| 2026-10-05 | `8a10c23` | `83a8998` | exclusions: close E-016 from the observed Run 006 profile restore (DEC-071) |
| 2026-10-05 | `0ef8c28` | `24c37ef` | join: register the Run 006 restic-window frame in KNOWN_DIVERGENCE (DEC-060) |
| 2026-10-05 | `26244fd` | `1065a9a` | join: register a second Run 006 restic-window frame in KNOWN_DIVERGENCE (DEC-060) |
| 2026-10-05 | `7b4e564` | `08d1bdf` | evaluate_run006: end the fleet drift-control window at run_end |
| 2026-10-05 | `9fbd0cc` | `9a814c6` | baseline_rules: exploratory rule-based baseline R1/R2/R3 (DEC-076) |
| 2026-10-20 | `0a44177` | `48060fa` | tools/figures: build scripts for thesis Figure 3.1 (DEC-077) |
