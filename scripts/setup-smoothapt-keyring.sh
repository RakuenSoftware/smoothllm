#!/usr/bin/env bash
# Idempotently fetch and install RakuenSoftware's smoothapt archive keyring.
set -euo pipefail

KEY_URL="${SMOOTHAPT_KEY_URL:-https://updates.rakuensoftware.com/smooth-archive-keyring.gpg}"
DEST="${1:-/etc/apt/keyrings/smooth-archive-keyring.gpg}"

for bin in curl install; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "ERROR: required tool '$bin' not found" >&2
    exit 2
  fi
done

TMPKEY="$(mktemp)"
trap 'rm -f "$TMPKEY"' EXIT

curl -fsSL "$KEY_URL" -o "$TMPKEY"
install -d -m 0755 "$(dirname "$DEST")"
install -m 0644 "$TMPKEY" "$DEST"
echo "Installed smoothapt archive keyring to ${DEST}"
