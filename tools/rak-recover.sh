#!/usr/bin/env bash
# Watch for a RAK4631 entering Nordic DFU mode, then flash a DFU package.
#
# The RAK firmware images are vendor downloads and are deliberately NOT tracked
# in this repo. Point RAK_DIR at the directory holding them (default ~/rak_rui3);
# it must contain:
#     nrfutil-venv/bin/nrfutil                virtualenv with nordicsemi nrfutil
#     current/RAK4631_latest_dfu_package.zip  or override with PKG=
#
# Usage:
#     tools/rak-recover.sh                    # defaults
#     RAK_DIR=/path PKG=other.zip tools/rak-recover.sh
#
# Then double-tap the board reset button. The Nordic bootloader exposes a
# transient CDC port for roughly 40-120 s before timing out.
#
# IMPORTANT: match on the Nordic vendor ID (1915), never on /dev/ttyACM0 --
# on this bench ttyACM0 is usually an STM32 ST-Link, and flashing it would be
# the wrong device entirely.

set -uo pipefail

RAK_DIR="${RAK_DIR:-$HOME/rak_rui3}"
PKG="${PKG:-current/RAK4631_latest_dfu_package.zip}"
TIMEOUT="${TIMEOUT:-300}"
NORDIC_VID=1915

cd "$RAK_DIR" || { echo "RAK_DIR not found: $RAK_DIR" >&2; exit 1; }
LOG="${LOG:-$RAK_DIR/recover.out}"
[ -f "$PKG" ] || { echo "DFU package not found: $RAK_DIR/$PKG" >&2; exit 1; }

vid_of () { udevadm info -q property -n "$1" 2>/dev/null | sed -n 's/^ID_VENDOR_ID=//p'; }
pid_of () { udevadm info -q property -n "$1" 2>/dev/null | sed -n 's/^ID_MODEL_ID=//p'; }

echo "=== watcher armed $(date) -- waiting for Nordic DFU (VID $NORDIC_VID) ===" > "$LOG"
found=""
for i in $(seq 1 "$TIMEOUT"); do
  for d in /dev/ttyACM*; do
    [ -e "$d" ] || continue
    if [ "$(vid_of "$d")" = "$NORDIC_VID" ]; then
      found="$d"
      echo "=== DFU port $d ($(vid_of "$d"):$(pid_of "$d")) appeared, iter $i $(date) ===" >> "$LOG"
      break
    fi
  done
  [ -n "$found" ] && break
  sleep 1
done

if [ -z "$found" ]; then
  echo "=== NO_DFU_PORT_FOUND after ${TIMEOUT}s ===" >> "$LOG"
  echo "No Nordic DFU port appeared. Did you double-tap reset?" >&2
  exit 2
fi

sleep 2
echo "=== flashing $PKG -> $found ===" >> "$LOG"
./nrfutil-venv/bin/nrfutil dfu usb-serial -pkg "$PKG" -p "$found" >> "$LOG" 2>&1
rc=$?
echo "=== FLASH_EXIT=$rc $(date) ===" >> "$LOG"

sleep 6
echo "=== post-flash ttyACM map ===" >> "$LOG"
for d in /dev/ttyACM*; do
  [ -e "$d" ] || continue
  echo "$d -> $(vid_of "$d") ($(udevadm info -q property -n "$d" | sed -n 's/^ID_MODEL=//p'))" >> "$LOG"
done
echo "=== watcher done $(date) ===" >> "$LOG"
tail -5 "$LOG"
exit $rc
