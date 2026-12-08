#!/usr/bin/env bash
# smoothiso hook: post-install configuration inside the target chroot/system.
set -euo pipefail

# Ensure 'render' group exists for least-privilege /dev/kfd and /dev/dri/renderD* access.
if ! getent group render >/dev/null 2>&1; then
  groupadd --system render
fi

# Verify APT pins do not permit forbidden metapackages or external amdgpu-dkms.
if command -v apt-cache >/dev/null 2>&1; then
  for pkg in linux-image-smoothkernel amdgpu-dkms amdrocm amdrocm-core-sdk; do
    candidate="$(apt-cache policy "$pkg" 2>/dev/null | awk '/Candidate:/ {print $2}')"
    if [[ -n "$candidate" && "$candidate" != "(none)" ]]; then
      echo "ERROR: forbidden package '$pkg' has installable candidate '$candidate'" >&2
      exit 1
    fi
  done
fi
