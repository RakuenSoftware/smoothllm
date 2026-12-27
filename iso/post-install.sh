#!/usr/bin/env bash
# SmoothLLM debian-installer late_command hook (runs inside /target via in-target).
# Installs embedded SmoothLLM .deb packages, sets up smoothapt + AMD ROCm keyrings,
# installs pinned SmoothKernel and backports Mesa/firmware, enables services,
# writes SmoothLLM login branding, and verifies APT policy.
set -euo pipefail

LOG_FILE="/var/log/smoothllm-post-install.log"
mkdir -p "$(dirname "$LOG_FILE")"
exec > >(tee -a "$LOG_FILE") 2>&1

STAGE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=iso/product.env
source "${STAGE_DIR}/product.env"

export DEBIAN_FRONTEND=noninteractive

echo "==> Running SmoothLLM post-install (${PRODUCT_VERSION})..."

# 1. Install core embedded SmoothLLM .deb packages only (avoiding duplicate vendor
#    channel packages that conflict with smoothllm-apt-config's APT sources).
CORE_DEBS=()
for pattern in \
  "${STAGE_DIR}/debs"/smoothllm-apt-config_*.deb \
  "${STAGE_DIR}/debs"/smoothllm-tools_*.deb \
  "${STAGE_DIR}/debs"/smoothllm-ui_*.deb \
  "${STAGE_DIR}/debs"/smoothllm-tuned-profiles_*.deb; do
  if [[ -f "$pattern" ]]; then
    CORE_DEBS+=("$pattern")
  fi
done
if [[ ${#CORE_DEBS[@]} -gt 0 ]]; then
  echo "==> Installing core SmoothLLM packages: ${CORE_DEBS[*]}"
  apt-get install -y --no-install-recommends "${CORE_DEBS[@]}"
else
  echo "WARNING: no core SmoothLLM .deb packages found in ${STAGE_DIR}/debs" >&2
fi

# 2. Fetch archive keyrings (smoothapt + AMD ROCm) when network is available
if [[ -x /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh ]]; then
  /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh || true
fi
if [[ -x /usr/share/smoothllm/scripts/setup-rocm-keyring.sh ]]; then
  /usr/share/smoothllm/scripts/setup-rocm-keyring.sh || true
fi

# 3. Refresh APT and install pinned SmoothKernel + backports Mesa/firmware + optional Aimee stack
if apt-get update; then
  apt-get install -y --no-install-recommends \
    "${SMOOTHLLM_KERNEL_IMAGE}" \
    "${SMOOTHLLM_KERNEL_HEADERS}" \
    mesa-vulkan-drivers \
    libvulkan1 \
    firmware-amd-graphics || true

  if [[ "${SMOOTHLLM_INCLUDE_ROCM:-1}" == "1" ]]; then
    ROCM_PKGS=("${SMOOTHLLM_ROCM_RUNTIME_OVERRIDE:-smoothllm-rocm-therock}")
    read -r -a ROCM_TARGET_LIST <<< "${SMOOTHLLM_ROCM_TARGETS:-gfx1100 gfx906}"
    for arch in "${ROCM_TARGET_LIST[@]}"; do
      ROCM_PKGS+=("smoothllm-rocm-therock-${arch}")
    done
    apt-get install -y --no-install-recommends "${ROCM_PKGS[@]}" || true
    if [[ "${SMOOTHLLM_INCLUDE_RADIANCE:-1}" == "1" ]]; then
      apt-get install -y --no-install-recommends smooth-radiance || true
    fi
  fi

  # Default general-purpose engine: llama.cpp
  if [[ "${SMOOTHLLM_INCLUDE_LLAMACPP:-1}" == "1" ]]; then
    apt-get install -y --no-install-recommends smoothllm-backend-llamacpp || true
  fi

  # First-class native heterogeneous engine: Smoothinfer (opt-out with SMOOTHLLM_INCLUDE_SMOOTHINFER=0)
  if [[ "${SMOOTHLLM_INCLUDE_SMOOTHINFER:-1}" == "1" ]]; then
    SI_PKGS=("smoothllm-backend-smoothinfer" "smoothllm-backend-smoothinfer-vulkan")
    if [[ "${SMOOTHLLM_INCLUDE_ROCM:-1}" == "1" ]]; then
      SI_PKGS+=("smoothllm-backend-smoothinfer-hip")
    fi
    apt-get install -y --no-install-recommends "${SI_PKGS[@]}" || true
  fi

  # First-class Aimee & aimee-native appliance defaults (ADR-0007; opt-out with SMOOTHLLM_INCLUDE_AIMEE=0)
  if [[ "${SMOOTHLLM_INCLUDE_AIMEE:-1}" == "1" ]]; then
    apt-get install -y --no-install-recommends \
      smoothllm-aimee-cli \
      smoothllm-aimee-server \
      smoothllm-aimee-native || true
  fi

  # Hardware-gated NVIDIA driver + CUDA runtime setup (clean no-op on AMD/CPU hosts;
  # selects legacy R580 proprietary for Pascal or nvidia-open for Turing–Blackwell).
  if [[ "${SMOOTHLLM_AUTO_NVIDIA:-1}" == "1" && -x /usr/share/smoothllm/scripts/setup-nvidia-drivers.sh ]]; then
    /usr/share/smoothllm/scripts/setup-nvidia-drivers.sh --yes || true
  fi
else
  echo "WARNING: apt-get update failed; check ${LOG_FILE}" >&2
fi

# 4. Ensure sudo is installed and configured for the first non-root user (UID >= 1000)
if ! command -v sudo >/dev/null 2>&1; then
  apt-get install -y --no-install-recommends sudo || true
fi
FIRST_USER="$(awk -F: '$3 >= 1000 && $3 < 60000 && $1 != "nobody" {print $3 ":" $1}' /etc/passwd | sort -n | head -n 1 | cut -d: -f2)"
if [[ -n "$FIRST_USER" ]] && getent group sudo >/dev/null 2>&1; then
  echo "==> Adding first non-root user '${FIRST_USER}' to sudo group..."
  usermod -aG sudo "$FIRST_USER"
fi
if [[ -n "$FIRST_USER" ]] && getent group aimee >/dev/null 2>&1; then
  usermod -aG aimee "$FIRST_USER" || true
fi

# 5. Enable SmoothLLM services for first boot and refresh GRUB boot parameters
if command -v systemctl >/dev/null 2>&1; then
  systemctl enable smoothllm-hostctl.service || true
  systemctl enable smoothllm-admin.service || true
  systemctl enable smoothllm-gateway.service || true
  systemctl enable smoothllm-power-apply.service || true
  systemctl enable tuned.service || true
  if [[ -f /usr/lib/systemd/system/smoothinfer.service && -f /etc/default/smoothinfer ]] && command -v smoothinfer >/dev/null 2>&1; then
    systemctl enable smoothinfer.service || true
    if [[ -f /usr/lib/systemd/system/aimee-native-smoothinfer.service ]] && command -v aimee-native >/dev/null 2>&1; then
      systemctl enable aimee-native-smoothinfer.service || true
    fi
  fi
  if [[ -f /usr/lib/systemd/system/smoothllm-aimee-server.service ]] && { command -v aimee-embedded >/dev/null 2>&1 || command -v aimee-server >/dev/null 2>&1; }; then
    systemctl enable postgresql.service || true
    if command -v smoothllm-aimee-configure >/dev/null 2>&1; then
      smoothllm-aimee-configure --apply --no-probe || true
    fi
    systemctl enable smoothllm-aimee-server.service || true
  fi
fi

# Refresh GRUB so /etc/default/grub.d/90-smoothllm.cfg (iommu=pt amdgpu.ppfeaturemask=0xffffffff)
# is active on first boot.
if command -v update-grub >/dev/null 2>&1 && [[ -d /boot/grub ]]; then
  update-grub || true
fi

# 6. Write SmoothLLM console/SSH branding
cat > /etc/issue <<EOF
${PRODUCT_NAME} ${PRODUCT_VERSION} (Debian Trixie) \n \l

Admin Web UI: https://\4/
Diagnostics:  smoothllm-diag inspect

EOF

cat > /etc/motd <<EOF

Welcome to ${PRODUCT_NAME} ${PRODUCT_VERSION} (Debian Trixie + SmoothKernel)
  Admin Web UI: https://<host-ip>/ (API loopback: http://127.0.0.1:8420)
  Diagnostics:  smoothllm-diag inspect
  Install log:  ${LOG_FILE}

EOF

# 7. Verify forbidden metapackages remain blocked
if command -v smoothllm-diag >/dev/null 2>&1; then
  smoothllm-diag apt status || true
fi

echo "==> SmoothLLM post-install complete."
