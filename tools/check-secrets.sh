#!/usr/bin/env bash
# Pre-push gate for the LoRaWAN thesis testbed.
#
# Fails if key material, personal identifiers, or lab hardware serials are
# TRACKED in this repository. Run before every push:
#
#     tools/check-secrets.sh
#
# Exit 0 = clean, 1 = something must be removed before pushing.
#
# It matches key *values*, not variable names -- main.cpp legitimately refers to
# nwkKey/appKey as identifiers. It excludes itself from the scan, since it
# necessarily contains the patterns it searches for.

set -uo pipefail
cd "$(git rev-parse --show-toplevel)" || exit 1
fail=0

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
check 'DevEUI literals'      'devEUI *= *0x[0-9A-Fa-f]{16}|DevEUI=[0-9A-Fa-f]{16}'
check 'personal email'       '@gmail\.com'
check 'absolute home paths'  '/home/[a-z]+'
check 'internal hosts / IPs' '0x5\.net|172\.18\.[0-9]'
check 'lab hardware serials' '0670FF|0671FF|<usb-serial>|<usb-serial>'

if [ "$fail" -ne 0 ]; then
  echo
  echo 'Refusing to vouch for this tree. Remove the material above, or gitignore'
  echo 'the file and git rm --cached it, before pushing.'
fi
exit $fail
