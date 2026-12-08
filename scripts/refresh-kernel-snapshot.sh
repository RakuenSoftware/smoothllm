#!/usr/bin/env bash
# Refresh the dated kernel.org mainline/stable snapshot per docs/LINUX-7.4-INTEGRATION.md.
set -euo pipefail

if ! command -v curl >/dev/null 2>&1; then
  echo "ERROR: curl is required" >&2
  exit 2
fi

echo "# Kernel.org snapshot as of $(date -u +%Y-%m-%dT%H:%M:%SZ)"
curl -fsSL https://www.kernel.org/finger_banner
