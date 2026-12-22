#!/usr/bin/env bash
# Pre-push gate for the LoRaWAN thesis testbed.
#
# Fails if key material, personal identifiers, lab hardware serials, or gateway
# EUIs are TRACKED in this repository. Run before every push:
#
#     tools/check-secrets.sh
#
# Exit 0 = clean, 1 = something must be removed before pushing,
# 2 = a check could not run (an untracked value list missing/empty), so the
# tree is NOT vouched for. Never treat 2 as a pass.
#
# It matches key *values*, not variable names -- main.cpp legitimately refers to
# nwkKey/appKey as identifiers. It excludes itself from the scan, since it
# necessarily contains the patterns it searches for.

set -uo pipefail
cd "$(git rev-parse --show-toplevel)" || exit 1
fail=0
skip=0   # a check that could not run; exit 2 (DEC-074 follow-up)

check () {
  local label=$1 regex=$2 flags=${3:--lE} hits
  hits=$(git ls-files -z -- ':!tools/check-secrets.sh' | xargs -0 grep $flags "$regex" 2>/dev/null || true)
  if [ -n "$hits" ]; then
    printf 'FAIL  %s\n' "$label"
    printf '        %s\n' $hits
    fail=1
  else
    printf 'ok    %s\n' "$label"
  fi
}

check 'OTAA root key values' 'nwkKey\[\] *= *\{ *0x|appKey\[\] *= *\{ *0x|NwkKey=[0-9A-Fa-f]{32}|AppKey=[0-9A-Fa-f]{32}'
# DevEUI check is in TWO parts.
# 1. Syntactic: the C and AT forms. Narrow, and deliberately so.
# 2. Value-based: the real fleet EUIs, read from the UNTRACKED pipeline/roster.py.
#
# A purely syntactic widening to any quoted 16-hex literal was tried on 2026-08-30 and
# REVERTED: it fired on four files and every one was a false positive -- the zero-EUI
# sentinel, sample placeholders, synthetic payload bytes in a selftest, and a stock
# gateway EUI in an upstream .example. Zero true positives. A gate that cries wolf is
# one you learn to ignore; match secret VALUES, not shapes.
#
# CORRECTION 2026-12-22 (DEC-079): the "stock gateway EUI" in that list was not stock.
# It was the spare gateway's real EUI. The conclusion stands -- match VALUES -- but the
# value list had no gateway EUIs on it. The gateway EUI check below closes that.
check 'DevEUI literals'      'devEUI *= *0x[0-9A-Fa-f]{16}|DevEUI=[0-9A-Fa-f]{16}'
check 'personal email'       '@gmail\.com'
check 'absolute home paths'  '/home/[a-z]+'
check 'internal hosts / IPs' '0x5\.net|172\.18\.[0-9]'
check 'ST-Link serial prefixes'  '0670FF|0671FF'

# --- DevEUI values, driven by the untracked roster -------------------------------
# The nine fleet DevEUIs nearly reached a tracked file on 2026-08-30 because the
# syntactic check above only matches the C and AT forms. This catches them by VALUE.
# The gate file itself stays clean: the values are read from pipeline/roster.py, which
# is gitignored.
ROSTER="pipeline/roster.py"
if [ -f "$ROSTER" ]; then
  EUIS=$(grep -oE '"[0-9a-fA-F]{16}"' "$ROSTER" | tr -d '"' | sort -u)
  if [ -n "$EUIS" ]; then
    PAT=$(echo "$EUIS" | paste -sd'|' -)
    check 'DevEUI values (roster)' "$PAT"
  else
    echo "SKIP  DevEUI values (roster) - $ROSTER has no EUIs, cannot verify"
    skip=1
  fi
else
  # A check that cannot run must SAY SO. Silently passing is the same failure as an
  # absence that carries no information.
  echo "SKIP  DevEUI values (roster) - $ROSTER absent, cannot verify"
  skip=1
fi

# --- Hardware serials, driven by the untracked list --------------------------------
# Until DEC-074 (2026-10-03) the full USB-bridge serials were hard-coded in the pattern
# above -- which published them in THIS file, the one file the gate never scans. They
# now live in the UNTRACKED tools/lab-serials.txt (gitignored), one serial per line,
# '#' comments allowed, and are matched by VALUE, as the roster DevEUIs are.
SERIALS="tools/lab-serials.txt"
if [ -f "$SERIALS" ]; then
  SPAT=$(grep -vE '^[[:space:]]*(#|$)' "$SERIALS" | sort -u | paste -sd'|' -)
  if [ -n "$SPAT" ]; then
    check 'hardware serial values (list)' "$SPAT"
  else
    echo "SKIP  hardware serial values (list) - $SERIALS is empty, cannot verify"
    skip=1
  fi
else
  echo "SKIP  hardware serial values (list) - $SERIALS absent, cannot verify"
  skip=1
fi

# --- Gateway EUIs, driven by the untracked list ------------------------------------
# A gateway EUI identifies lab hardware just as a DevEUI does, and until 2026-12-22 no
# check here covered one: the spare gateway's real EUI sat in
# gateway/lr1302/global_conf.json.example and passed every run of this gate (DEC-079).
# Gateway EUIs now live in the UNTRACKED tools/lab-gateway-euis.txt (gitignored), one
# 16-hex EUI per line, '#' comments allowed. They are matched by VALUE, in either case
# and in either byte order.
GWEUIS="tools/lab-gateway-euis.txt"
if [ -f "$GWEUIS" ]; then
  GRAW=$(grep -vE '^[[:space:]]*(#|$)' "$GWEUIS" | sed 's/[[:space:]]//g')
  if [ -z "$GRAW" ]; then
    echo "SKIP  gateway EUI values (list) - $GWEUIS is empty, cannot verify"
    skip=1
  elif printf '%s\n' "$GRAW" | grep -qvE '^[0-9A-Fa-f]{16}$'; then
    echo "SKIP  gateway EUI values (list) - $GWEUIS has a line that is not a 16-hex EUI, cannot verify"
    skip=1
  else
    GPAT=$(for e in $GRAW; do
             echo "$e"
             echo "$e" | fold -w2 | tac | tr -d '\n'; echo
           done | sort -u | paste -sd'|' -)
    check 'gateway EUI values (list)' "$GPAT" -liE
  fi
else
  echo "SKIP  gateway EUI values (list) - $GWEUIS absent, cannot verify"
  skip=1
fi

if [ "$fail" -ne 0 ]; then
  echo
  echo 'Refusing to vouch for this tree. Remove the material above, or gitignore'
  echo 'the file and git rm --cached it, before pushing.'
fi
[ "$fail" -ne 0 ] && exit 1
if [ "$skip" -ne 0 ]; then
  echo
  echo 'A check could not run (SKIP above). Restore the untracked file before'
  echo 'pushing -- an unverifiable tree is not a clean one.'
  exit 2
fi
exit 0
