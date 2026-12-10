#!/usr/bin/env bash
# smoothiso hook: emit package list for SmoothLLM headless Milestone 0.1 image.
# Never installs unpinned metapackages (linux-image-smoothkernel, amdrocm)
# or external amdgpu-dkms.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=iso/product.env
source "${SCRIPT_DIR}/product.env"

PACKAGES=(
  # Pinned SmoothKernel (exact version, never unpinned metapackage)
  "${SMOOTHLLM_KERNEL_IMAGE}"
  "${SMOOTHLLM_KERNEL_HEADERS}"

  # Base headless administration & diagnostics
  "sudo"
  "python3"
  "ethtool"
  "pciutils"
  "usbutils"
  "numactl"
  "hwloc"
  "lm-sensors"
  "curl"
  "ca-certificates"
  "gnupg"
  "jq"
  "openssh-server"

  # Vulkan / RADV + AMD firmware (pinned to trixie-backports via 90-smoothllm-pins.pref)
  "mesa-vulkan-drivers"
  "libvulkan1"
  "vulkan-tools"
  "firmware-amd-graphics"

  # Pinned AMD ROCm 10.2 runtime for gfx1100 (optional: set SMOOTHLLM_INCLUDE_ROCM=0 for Vulkan/CPU-only)
)

if [[ "${SMOOTHLLM_INCLUDE_ROCM:-1}" == "1" ]]; then
  PACKAGES+=("${SMOOTHLLM_ROCM_RUNTIME}")
fi

printf '%s\n' "${PACKAGES[@]}"
