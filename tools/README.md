# tools/

Helper scripts for the testbed. All take configuration from environment
variables so no absolute path or hardware serial is baked into the repo.

| Script | Purpose |
|---|---|
| `check-secrets.sh` | Pre-push gate. Fails if key values, personal identifiers, lab hardware serials or gateway EUIs are tracked. **Run before every push.** |
| `build-stm32-fw.sh` | Build the STM32 B-L072Z firmware from the thesis fork, verifying Mechanism B is actually present in the submodule before building. |
| `rak-recover.sh` | Watch for a RAK4631 in Nordic DFU mode and flash a DFU package. |
| `rak-detect.sh` | Report which non-ST-Link USB serial devices appear, to diagnose a board that will not enumerate. |
| `public-dataset/build_public_dataset.py` | Build the published copy of the run exports and stored results: device and gateway EUIs replaced by placeholders, home paths rewritten, then a leak scan by value. Reads the untracked value lists. |

## Environment variables

| Variable | Default | Used by |
|---|---|---|
| `RAK_DIR` | `~/rak_rui3` | `rak-recover.sh`, `rak-detect.sh` |
| `PKG` | `current/RAK4631_latest_dfu_package.zip` | `rak-recover.sh` |
| `TIMEOUT` | 300 / 240 s | `rak-recover.sh`, `rak-detect.sh` |
| `SRC_DIR` | `~/lora-modem` | `build-stm32-fw.sh` |
| `BRANCH` | `adr-abuse-mechB` | `build-stm32-fw.sh` |
| `REGION` | `US915` | `build-stm32-fw.sh` |
| `ARM_TOOLCHAIN_DIR` | none | MKR WAN 1310 PlatformIO env |

## What is deliberately not here

The RAK4631 vendor firmware images (`.hex`, `.zip`) and the `nrfutil-rs` binary
are redistributable vendor downloads, roughly 76 MB in total. They are not this
project's work and are not tracked. Keep them in `RAK_DIR` on the lab host; they
are covered by the host backup.

## Gotcha worth remembering

Never target `/dev/ttyACM0` by name when flashing. On this bench it is usually an
STM32 ST-Link, and the numbering changes on every replug. `rak-recover.sh` matches
on the Nordic vendor ID (1915) instead; the collector drivers use the
`/dev/lora-*` udev symlinks.
