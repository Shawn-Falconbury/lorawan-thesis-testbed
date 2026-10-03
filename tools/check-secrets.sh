#!/usr/bin/env bash
# Pre-push gate for the LoRaWAN thesis testbed.
#
# Fails if key material, personal identifiers, or lab hardware serials are
# TRACKED in this repository. Run before every push:
#
#     tools/check-secrets.sh
#
# Exit 0 = clean, 1 = something must be removed before pushing,
# 2 = a check could not run (untracked roster or serial list missing/empty), so the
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
  local label=$1 regex=$2 hits
  hits=$(git ls-files -z -- ':!tools/check-secrets.sh' | xargs -0 grep -lE "$regex" 2>/dev/null || true)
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
