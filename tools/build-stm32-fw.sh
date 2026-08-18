#!/usr/bin/env bash
# Build the STM32 B-L072Z-LRWAN1 firmware from the thesis fork.
#
# Builds the LoRaWAN 1.1 node firmware including the Mechanism B ADR-abuse
# toggle, which lives on branch adr-abuse-mechB of the fork plus a matching
# commit in the loramac-node submodule.
#
# Usage:
#     tools/build-stm32-fw.sh                  # build in ~/lora-modem
#     SRC_DIR=/tmp/build tools/build-stm32-fw.sh
#
# NOTE ON THE PREDECESSOR SCRIPT: an earlier version of this did
#     cd $HOME && rm -rf lora-modem && git clone https://github.com/hardwario/lora-modem
# which (a) destroyed any local work in that directory without asking and
# (b) cloned UPSTREAM, so the resulting build silently lacked Mechanism B.
# This version refuses to clobber an existing tree and clones the fork.

set -euo pipefail

FORK_URL="${FORK_URL:-https://github.com/Shawn-Falconbury/lora-modem.git}"
BRANCH="${BRANCH:-adr-abuse-mechB}"
SRC_DIR="${SRC_DIR:-$HOME/lora-modem}"
REGION="${REGION:-US915}"

if [ -d "$SRC_DIR/.git" ]; then
  echo "Using existing checkout: $SRC_DIR"
  cur=$(git -C "$SRC_DIR" rev-parse --abbrev-ref HEAD)
  if [ "$cur" != "$BRANCH" ]; then
    echo "WARNING: $SRC_DIR is on branch '$cur', not '$BRANCH'." >&2
    echo "Refusing to switch branches automatically -- check it out yourself." >&2
    exit 1
  fi
  if [ -n "$(git -C "$SRC_DIR" status --porcelain)" ]; then
    echo "WARNING: $SRC_DIR has uncommitted changes. Building them as-is." >&2
  fi
elif [ -e "$SRC_DIR" ]; then
  echo "$SRC_DIR exists but is not a git checkout. Refusing to touch it." >&2
  exit 1
else
  echo "Cloning $FORK_URL ($BRANCH) into $SRC_DIR"
  git clone -b "$BRANCH" "$FORK_URL" "$SRC_DIR"
fi

git -C "$SRC_DIR" submodule update --init --recursive

echo "=== submodule commit (must carry g_adr_defy) ==="
git -C "$SRC_DIR/lib/loramac-node" log --oneline -1
if ! grep -q g_adr_defy "$SRC_DIR/lib/loramac-node/src/mac/LoRaMac.c"; then
  echo "ERROR: g_adr_defy not present in the submodule -- Mechanism B is missing." >&2
  echo "Check that .gitmodules points at the fork, not upstream." >&2
  exit 1
fi
echo "Mechanism B present."

cd "$SRC_DIR"
echo "=== building (B-L072Z, region $REGION) ==="
make -j"$(nproc)" \
  FACTORY_RESET_PIN=0 \
  TCXO_PIN=1 \
  DETACHABLE_LPUART=0 \
  DEFAULT_ACTIVE_REGION="$REGION" \
  release

echo "=== artefacts ==="
ls -la build/release/firmware.* 2>/dev/null || true
sha256sum build/release/firmware.bin 2>/dev/null || true
