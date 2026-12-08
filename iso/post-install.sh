#!/usr/bin/env bash
# SmoothLLM debian-installer late_command hook (runs inside /target via in-target).
# Installs embedded SmoothLLM .deb packages, sets up smoothapt + AMD ROCm keyrings,
# installs pinned SmoothKernel and backports Mesa/firmware, and verifies APT policy.
set -euo pipefail

STAGE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=iso/product.env
source "${STAGE_DIR}/product.env"

export DEBIAN_FRONTEND=noninteractive

# 1. Install embedded SmoothLLM .deb packages (smoothllm-tools, smoothllm-apt-config, smoothllm-tuned-profiles)
if compgen -G "${STAGE_DIR}/debs/*.deb" >/dev/null; then
  apt-get install -y --no-install-recommends "${STAGE_DIR}"/debs/*.deb
fi

# 2. Fetch archive keyrings (smoothapt + AMD ROCm) when network is available
if [[ -x /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh ]]; then
  /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh || true
fi
if [[ -x /usr/share/smoothllm/scripts/setup-rocm-keyring.sh ]]; then
  /usr/share/smoothllm/scripts/setup-rocm-keyring.sh || true
fi

# 3. Refresh APT and install pinned SmoothKernel + backports Mesa/firmware
if apt-get update; then
  apt-get install -y --no-install-recommends \
    "${SMOOTHLLM_KERNEL_IMAGE}" \
    "${SMOOTHLLM_KERNEL_HEADERS}" \
    mesa-vulkan-drivers \
    libvulkan1 \
    firmware-amd-graphics || true

  if [[ "${SMOOTHLLM_INCLUDE_ROCM:-0}" == "1" ]]; then
    apt-get install -y --no-install-recommends "${SMOOTHLLM_ROCM_RUNTIME}" || true
  fi
fi

# 4. Verify forbidden metapackages remain blocked
if command -v smoothllm-diag >/dev/null 2>&1; then
  smoothllm-diag apt status || true
fi
