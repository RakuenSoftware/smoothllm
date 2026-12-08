#!/usr/bin/env bash
# Idempotently fetch and install AMD's ROCm Debian 13 APT archive signing key.
set -euo pipefail

KEY_URL="${AMD_ROCM_KEY_URL:-https://stable.repo.amd.com/rocm/gpg/packages.gpg}"
DEST="${1:-/usr/share/keyrings/amd-rocm-archive-keyring.gpg}"

for bin in curl gpg install; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "ERROR: required tool '$bin' not found" >&2
    exit 2
  fi
done

TMPKEY="$(mktemp)"
trap 'rm -f "$TMPKEY"' EXIT

curl -fsSL "$KEY_URL" | gpg --dearmor --yes --output "$TMPKEY"
install -d -m 0755 "$(dirname "$DEST")"
install -m 0644 "$TMPKEY" "$DEST"
echo "Installed AMD ROCm archive keyring to ${DEST}"
