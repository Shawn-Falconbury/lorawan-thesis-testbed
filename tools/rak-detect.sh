#!/usr/bin/env bash
# Watch every /dev/ttyACM* and report each distinct USB device that appears,
# skipping STM32 ST-Links. Used to work out whether a RAK4631 is enumerating at
# all -- as an application, as a Nordic DFU bootloader (VID 1915), or not at all.
#
# A board that logs "new full-speed USB device" in dmesg with no follow-up
# descriptor read is faulting before or during USB init, and cannot be recovered
# over USB -- it needs SWD.
#
# Usage:  tools/rak-detect.sh            # watches for 240 s
#         TIMEOUT=60 tools/rak-detect.sh

set -uo pipefail

TIMEOUT="${TIMEOUT:-240}"
LOG="${LOG:-${RAK_DIR:-$HOME/rak_rui3}/detect.out}"
STLINK_VID=0483

mkdir -p "$(dirname "$LOG")"
echo "=== detect armed $(date) -- watching for non-ST-Link USB serial devices ===" > "$LOG"
seen=""

prop () { udevadm info -q property -n "$1" 2>/dev/null | sed -n "s/^$2=//p"; }

for i in $(seq 1 "$TIMEOUT"); do
  for d in /dev/ttyACM*; do
    [ -e "$d" ] || continue
    v=$(prop "$d" ID_VENDOR_ID)
    [ "$v" = "$STLINK_VID" ] && continue     # skip STM32 ST-Links
    p=$(prop "$d" ID_MODEL_ID)
    n=$(prop "$d" ID_MODEL)
    s=$(prop "$d" ID_SERIAL_SHORT)
    key="$d:$v:$p:$s"
    case "$seen" in
      *"$key"*) : ;;
      *) echo "[$(date +%H:%M:%S) iter $i] $d -> $v:$p ($n) serial=$s" | tee -a "$LOG"
         seen="$seen $key" ;;
    esac
  done
  sleep 1
done
echo "=== detect done $(date) ===" >> "$LOG"
