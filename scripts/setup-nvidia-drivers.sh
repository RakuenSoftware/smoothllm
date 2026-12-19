#!/usr/bin/env bash
# SmoothLLM hardware-gated NVIDIA driver + CUDA runtime setup.
#
# Automatically detects NVIDIA GPUs via PCI sysfs (/sys/bus/pci/devices/*) and
# exits cleanly as a no-op (status 0) on AMD-only or CPU-only hosts without
# touching /etc/apt/.
#
# When NVIDIA hardware IS present, automatically selects the correct driver
# branch and APT pinning profile:
#   - Pascal (sm_60 / sm_61, e.g. GTX 10xx / Titan X(p) / P100 / P40 / P4):
#       NVIDIA dropped Pascal in R590+ / CUDA 13.x and Pascal lacks GSP
#       firmware (cannot use nvidia-open). Activates the Debian 12 R580 LTS
#       repo + proprietary pins and installs:
#         nvidia-driver-pinning-580 + cuda-drivers-580 + libcublas-12-9
#   - Turing (sm_75), Ampere (sm_80/86), Ada (sm_89), Hopper (sm_90),
#     Blackwell (sm_100/120/121, e.g. RTX 20xx–50xx):
#       Activates the Debian 13 CUDA repo + open-module pins and installs:
#         nvidia-kernel-open-dkms + nvidia-driver-cuda (or nvidia-open) + libcublas
#   - Containers (LXC / Docker / Podman with GPU passthrough):
#       Never installs kernel DKMS modules; installs only userspace libcublas
#       and smooth-radiance-cuda (if available in configured APT repos).
#   - Mixed Pascal + Blackwell in one host:
#       Kernel-incompatible (Pascal requires closed <= R580; Blackwell requires
#       open >= R570). Refuses with a clear error (exit 2).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

CHECK_ONLY=0
ASSUME_YES=0
DRY_RUN=0
RUNTIME_ONLY=0
NO_RADIANCE=0
FORCE_INSTALL=0
SIMULATE_PCI=""
SIMULATE_CONTAINER=0
SIMULATE_BARE_METAL=0

usage() {
  cat <<'EOF'
Usage: setup-nvidia-drivers.sh [OPTIONS]

Hardware-gated NVIDIA driver and CUDA runtime installer for SmoothLLM.
Exits 0 immediately without modifying APT if no NVIDIA GPU is detected.

Options:
  --check                  Detect NVIDIA hardware, select driver profile, and exit
  -y, --yes                Non-interactive install (for ISO post-install / firstboot)
  --dry-run                Print APT actions that would be taken without making changes
  --runtime-only           Install only userspace CUDA runtime (libcublas) + smooth-radiance-cuda
  --no-radiance            Skip installing smooth-radiance-cuda even when available in APT
  --force                  Reinstall/switch driver packages even if nvidia-smi is working
  --simulate-pci <ids>     Comma-separated hex PCI device IDs (or 'none') for testing
  --simulate-container     Simulate container environment (for testing)
  --simulate-bare-metal    Simulate bare-metal host environment (for testing in CI containers)
  -h, --help               Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check) CHECK_ONLY=1; shift ;;
    -y|--yes) ASSUME_YES=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --runtime-only) RUNTIME_ONLY=1; shift ;;
    --no-radiance) NO_RADIANCE=1; shift ;;
    --force) FORCE_INSTALL=1; shift ;;
    --simulate-pci)
      SIMULATE_PCI="${2:?--simulate-pci requires an argument}"
      shift 2
      ;;
    --simulate-container) SIMULATE_CONTAINER=1; shift ;;
    --simulate-bare-metal) SIMULATE_BARE_METAL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "ERROR: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

log() {
  echo "[smoothllm-nvidia] $*"
}

warn() {
  echo "[smoothllm-nvidia] WARNING: $*" >&2
}

err() {
  echo "[smoothllm-nvidia] ERROR: $*" >&2
}

is_container() {
  if [[ "$SIMULATE_BARE_METAL" == "1" ]]; then
    return 1
  fi
  if [[ "$SIMULATE_CONTAINER" == "1" || "${SMOOTHLLM_SIMULATE_CONTAINER:-0}" == "1" ]]; then
    return 0
  fi
  if command -v systemd-detect-virt >/dev/null 2>&1; then
    if systemd-detect-virt --container >/dev/null 2>&1; then
      return 0
    fi
  fi
  if [[ -f /.dockerenv || -f /run/.containerenv ]]; then
    return 0
  fi
  if [[ -r /proc/1/environ ]] && tr '\0' '\n' < /proc/1/environ 2>/dev/null | grep -q '^container='; then
    return 0
  fi
  return 1
}

# Classify a single NVIDIA PCI device ID (hex string, with or without 0x prefix).
# Prints one of: pascal, volta, blackwell, pre-pascal, modern
classify_pci_device_id() {
  local raw="${1#0x}"
  raw="${raw#0X}"
  raw="${raw,,}"
  if [[ ! "$raw" =~ ^[0-9a-f]+$ ]]; then
    echo "modern"
    return
  fi
  local dev=$((16#$raw))

  # Pascal GP100 (0x15f0-0x15ff), GP102/GP104 (0x1b00-0x1bff),
  # GP106/GP107 (0x1c00-0x1cff), GP108 (0x1d00-0x1d5f; excludes Volta GV100 0x1db*).
  if (( (dev >= 0x15f0 && dev <= 0x15ff) ||
        (dev >= 0x1b00 && dev <= 0x1bff) ||
        (dev >= 0x1c00 && dev <= 0x1cff) ||
        (dev >= 0x1d00 && dev <= 0x1d5f) )); then
    echo "pascal"
    return
  fi

  # Volta GV100 (0x1db0-0x1dbf): sm_70, lacks GSP, also requires <= R580 proprietary.
  if (( dev >= 0x1db0 && dev <= 0x1dbf )); then
    echo "volta"
    return
  fi

  # Blackwell (B100/B200/GB200 0x29xx, RTX 50xx / GB20x 0x2bxx-0x2dxx, workstation 0x2fxx).
  if (( (dev >= 0x2900 && dev <= 0x29ff) ||
        (dev >= 0x2b00 && dev <= 0x2dff) ||
        (dev >= 0x2f00 && dev <= 0x2fff) )); then
    echo "blackwell"
    return
  fi

  # Pre-Pascal (Maxwell GM10x/GM20x, Kepler, Fermi): unsupported by smooth-radiance.
  if (( dev < 0x15f0 || (dev >= 0x17c0 && dev <= 0x17ff) )); then
    echo "pre-pascal"
    return
  fi

  # Turing (0x1e00+), Ampere, Ada Lovelace, Hopper: supported by nvidia-open.
  echo "modern"
}

PCI_DEVICE_IDS=()
DETECTED_FAMILIES=()
HAS_NVIDIA=0
HAS_PASCAL=0
HAS_VOLTA=0
HAS_BLACKWELL=0
HAS_PRE_PASCAL=0
HAS_MODERN=0

record_family() {
  local fam="$1"
  case "$fam" in
    pascal) HAS_PASCAL=1 ;;
    volta) HAS_VOLTA=1 ;;
    blackwell) HAS_BLACKWELL=1 ;;
    pre-pascal) HAS_PRE_PASCAL=1 ;;
    modern) HAS_MODERN=1 ;;
  esac
  local existing
  for existing in "${DETECTED_FAMILIES[@]:-}"; do
    [[ "$existing" == "$fam" ]] && return 0
  done
  DETECTED_FAMILIES+=("$fam")
}

detect_nvidia_hardware() {
  if [[ -n "$SIMULATE_PCI" ]]; then
    if [[ "${SIMULATE_PCI,,}" == "none" ]]; then
      HAS_NVIDIA=0
      return 0
    fi
    local IFS=','
    local id fam
    for id in $SIMULATE_PCI; do
      id="${id//[[:space:]]/}"
      [[ -z "$id" ]] && continue
      HAS_NVIDIA=1
      PCI_DEVICE_IDS+=("$id")
      fam="$(classify_pci_device_id "$id")"
      record_family "$fam"
    done
    return 0
  fi

  # 1. Scan PCI sysfs for NVIDIA display/compute controllers (vendor 0x10de,
  #    class 0x0300xx VGA or 0x0302xx 3D controller).
  local dev_dir vendor cls dev_id fam
  if [[ -d /sys/bus/pci/devices ]]; then
    for dev_dir in /sys/bus/pci/devices/*; do
      [[ -r "${dev_dir}/vendor" && -r "${dev_dir}/class" && -r "${dev_dir}/device" ]] || continue
      vendor="$(<"${dev_dir}/vendor")"
      [[ "${vendor,,}" == "0x10de" ]] || continue
      cls="$(<"${dev_dir}/class")"
      case "${cls,,}" in
        0x0300*|0x0302*)
          HAS_NVIDIA=1
          dev_id="$(<"${dev_dir}/device")"
          PCI_DEVICE_IDS+=("$dev_id")
          fam="$(classify_pci_device_id "$dev_id")"
          record_family "$fam"
          ;;
      esac
    done
  fi

  # 2. Container passthrough fallback when /sys/bus/pci is hidden.
  if [[ "$HAS_NVIDIA" == "0" && -e /dev/nvidia0 ]]; then
    HAS_NVIDIA=1
  fi

  # 3. Refine with live nvidia-smi compute_cap when driver is already loaded.
  if [[ "$HAS_NVIDIA" == "1" ]] && command -v nvidia-smi >/dev/null 2>&1; then
    local cc
    while IFS= read -r cc; do
      cc="${cc//[[:space:]]/}"
      [[ -z "$cc" ]] && continue
      case "$cc" in
        6.0|6.1|6.2) record_family "pascal" ;;
        7.0|7.2) record_family "volta" ;;
        10.*|12.*) record_family "blackwell" ;;
        7.5|8.*|9.*) record_family "modern" ;;
      esac
    done < <(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null || true)
  fi
}

detect_nvidia_hardware

IN_CONTAINER=0
if is_container; then
  IN_CONTAINER=1
fi

# Clean no-op on hosts without NVIDIA GPUs.
if [[ "$HAS_NVIDIA" == "0" ]]; then
  if [[ "$CHECK_ONLY" == "1" ]]; then
    echo "NVIDIA_DETECTED=false"
    echo "DRIVER_PROFILE=none"
    echo "GPU_FAMILIES=none"
    echo "CONTAINER=$([[ "$IN_CONTAINER" == "1" ]] && echo true || echo false)"
  else
    log "No NVIDIA GPU detected; skipping NVIDIA driver and APT configuration."
  fi
  exit 0
fi

# Determine driver profile and package selection.
DRIVER_PROFILE="modern-open"
APT_SOURCES_NAME="smoothllm-nvidia-cuda.sources"
APT_PINS_NAME="91-smoothllm-nvidia-pins.pref"
STALE_SOURCES_NAME="smoothllm-nvidia-cuda-pascal.sources"
STALE_PINS_NAME="91-smoothllm-nvidia-pascal-pins.pref"
KERNEL_DRIVER_PKGS=("nvidia-kernel-open-dkms" "nvidia-driver-cuda")
USERSPACE_PKGS=("libcublas-13-5")
CUDA_REPO_DISTRO="debian13"

if [[ "$HAS_PASCAL" == "1" || "$HAS_VOLTA" == "1" ]]; then
  if [[ "$HAS_BLACKWELL" == "1" ]]; then
    if [[ "$CHECK_ONLY" == "1" ]]; then
      echo "NVIDIA_DETECTED=true"
      echo "DRIVER_PROFILE=unsupported-mixed"
      echo "GPU_FAMILIES=$(IFS=,; echo "${DETECTED_FAMILIES[*]}")"
      echo "CONTAINER=$([[ "$IN_CONTAINER" == "1" ]] && echo true || echo false)"
    fi
    err "Incompatible mixed GPU topology detected (${DETECTED_FAMILIES[*]})."
    err "Pascal/Volta GPUs require the legacy proprietary R580 driver, whereas Blackwell requires nvidia-open."
    err "Split Pascal/Volta and Blackwell GPUs into separate hosts or VMs."
    exit 2
  fi
  if [[ "$HAS_PASCAL" == "1" ]]; then
    DRIVER_PROFILE="pascal-r580"
  else
    DRIVER_PROFILE="volta-r580"
  fi
  APT_SOURCES_NAME="smoothllm-nvidia-cuda-pascal.sources"
  APT_PINS_NAME="91-smoothllm-nvidia-pascal-pins.pref"
  STALE_SOURCES_NAME="smoothllm-nvidia-cuda.sources"
  STALE_PINS_NAME="91-smoothllm-nvidia-pins.pref"
  KERNEL_DRIVER_PKGS=("nvidia-driver-pinning-580" "cuda-drivers-580")
  USERSPACE_PKGS=("libcublas-12-9")
  CUDA_REPO_DISTRO="debian12"
elif [[ "$HAS_PRE_PASCAL" == "1" && "$HAS_MODERN" == "0" && "$HAS_BLACKWELL" == "0" ]]; then
  DRIVER_PROFILE="unsupported-pre-pascal"
  if [[ "$CHECK_ONLY" == "1" ]]; then
    echo "NVIDIA_DETECTED=true"
    echo "DRIVER_PROFILE=${DRIVER_PROFILE}"
    echo "GPU_FAMILIES=$(IFS=,; echo "${DETECTED_FAMILIES[*]}")"
    echo "CONTAINER=$([[ "$IN_CONTAINER" == "1" ]] && echo true || echo false)"
  fi
  err "Detected pre-Pascal NVIDIA GPU(s) (${PCI_DEVICE_IDS[*]}), which are below the minimum sm_60 requirement."
  exit 2
fi

if [[ "$CHECK_ONLY" == "1" ]]; then
  echo "NVIDIA_DETECTED=true"
  echo "DRIVER_PROFILE=${DRIVER_PROFILE}"
  echo "GPU_FAMILIES=$(IFS=,; echo "${DETECTED_FAMILIES[*]:-unknown}")"
  echo "PCI_DEVICE_IDS=$(IFS=,; echo "${PCI_DEVICE_IDS[*]:-passthrough}")"
  echo "CONTAINER=$([[ "$IN_CONTAINER" == "1" ]] && echo true || echo false)"
  echo "APT_SOURCES_FILE=${APT_SOURCES_NAME}"
  echo "APT_PINS_FILE=${APT_PINS_NAME}"
  if [[ "$IN_CONTAINER" == "1" || "$RUNTIME_ONLY" == "1" ]]; then
    echo "KERNEL_DRIVER_PACKAGES=none"
  else
    echo "KERNEL_DRIVER_PACKAGES=${KERNEL_DRIVER_PKGS[*]}"
  fi
  echo "USERSPACE_PACKAGES=${USERSPACE_PKGS[*]}"
  exit 0
fi

# Locate optional APT profile directory (installed package first, git checkout fallback).
OPTIONAL_APT_DIR="/usr/share/smoothllm/apt/optional"
if [[ ! -d "$OPTIONAL_APT_DIR" && -d "${REPO_ROOT}/packaging/apt" ]]; then
  OPTIONAL_APT_DIR="${REPO_ROOT}/packaging/apt"
fi

BUNDLED_KEYRING="/usr/share/keyrings/cuda-archive-keyring.gpg"
REPO_KEYRING="${REPO_ROOT}/packaging/keys/nvidia-cuda.gpg"

run_cmd() {
  if [[ "$DRY_RUN" == "1" ]]; then
    log "[dry-run] $*"
  else
    "$@"
  fi
}

require_root() {
  if [[ "$DRY_RUN" == "1" ]]; then
    return 0
  fi
  if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
    err "This script must run as root (or pass --check / --dry-run)."
    exit 1
  fi
}

ensure_cuda_keyring() {
  if [[ -s "$BUNDLED_KEYRING" ]]; then
    return 0
  fi
  if [[ -s "$REPO_KEYRING" ]]; then
    log "Installing bundled NVIDIA CUDA archive keyring to ${BUNDLED_KEYRING}"
    run_cmd install -D -m 0644 "$REPO_KEYRING" "$BUNDLED_KEYRING"
    return 0
  fi
  local keyring_url="https://developer.download.nvidia.com/compute/cuda/repos/${CUDA_REPO_DISTRO}/x86_64/cuda-keyring_1.1-1_all.deb"
  log "Fetching NVIDIA cuda-keyring from ${keyring_url}"
  if [[ "$DRY_RUN" == "1" ]]; then
    log "[dry-run] curl -fsSL ${keyring_url} -o /tmp/cuda-keyring.deb && dpkg -i /tmp/cuda-keyring.deb"
    return 0
  fi
  local tmp_deb
  tmp_deb="$(mktemp /tmp/cuda-keyring-XXXXXX.deb)"
  trap 'rm -f "$tmp_deb"' RETURN
  curl -fsSL "$keyring_url" -o "$tmp_deb"
  dpkg -i "$tmp_deb"
}

activate_apt_profile() {
  local src_file="${OPTIONAL_APT_DIR}/${APT_SOURCES_NAME}"
  local pin_file="${OPTIONAL_APT_DIR}/${APT_PINS_NAME}"
  local dst_sources="/etc/apt/sources.list.d/${APT_SOURCES_NAME}"
  local dst_pins="/etc/apt/preferences.d/${APT_PINS_NAME}"
  local stale_sources="/etc/apt/sources.list.d/${STALE_SOURCES_NAME}"
  local stale_pins="/etc/apt/preferences.d/${STALE_PINS_NAME}"

  if [[ ! -f "$src_file" || ! -f "$pin_file" ]]; then
    err "Missing SmoothLLM optional NVIDIA APT profile (${src_file} / ${pin_file})."
    exit 1
  fi

  ensure_cuda_keyring

  # Remove any opposite profile (e.g., switching between modern-open and pascal-r580)
  # so conflicting Pin-Priority: -1 stanzas never collide.
  if [[ -e "$stale_sources" ]]; then
    run_cmd rm -f "$stale_sources"
  fi
  if [[ -e "$stale_pins" ]]; then
    run_cmd rm -f "$stale_pins"
  fi

  log "Activating NVIDIA APT profile '${DRIVER_PROFILE}' (${APT_SOURCES_NAME}, ${APT_PINS_NAME})"
  run_cmd install -D -m 0644 "$src_file" "$dst_sources"
  run_cmd install -D -m 0644 "$pin_file" "$dst_pins"
}

apt_pkg_available() {
  local pkg="$1"
  local cand
  cand="$(apt-cache policy "$pkg" 2>/dev/null | awk '/Candidate:/ {print $2; exit}')"
  [[ -n "$cand" && "$cand" != "(none)" ]]
}

detect_active_driver_major() {
  if ! command -v nvidia-smi >/dev/null 2>&1; then
    echo ""
    return
  fi
  local ver
  ver="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -n 1 | tr -d '[:space:]')"
  if [[ "$ver" =~ ^([0-9]+)\. ]]; then
    echo "${BASH_REMATCH[1]}"
  else
    echo ""
  fi
}

log "Detected NVIDIA GPU(s): families=${DETECTED_FAMILIES[*]:-unknown} ids=${PCI_DEVICE_IDS[*]:-passthrough} profile=${DRIVER_PROFILE} container=${IN_CONTAINER}"

if [[ "$ASSUME_YES" != "1" && "$DRY_RUN" != "1" && -t 0 ]]; then
  read -r -p "[smoothllm-nvidia] Configure NVIDIA APT profile '${DRIVER_PROFILE}' and install packages? [y/N] " reply
  case "${reply,,}" in
    y|yes) ;;
    *)
      log "Aborted by user."
      exit 0
      ;;
  esac
fi

require_root
activate_apt_profile

export DEBIAN_FRONTEND=noninteractive
APT_OPTS=(-y --no-install-recommends)

run_cmd apt-get update -qq

# 1. Bare-metal kernel driver installation (skipped in containers and --runtime-only).
if [[ "$IN_CONTAINER" == "1" || "$RUNTIME_ONLY" == "1" ]]; then
  log "Container or --runtime-only mode: skipping kernel DKMS driver packages."
else
  ACTIVE_MAJOR="$(detect_active_driver_major)"
  NEED_DRIVER=1
  if [[ -n "$ACTIVE_MAJOR" && "$FORCE_INSTALL" != "1" ]]; then
    if [[ "$DRIVER_PROFILE" == "pascal-r580" || "$DRIVER_PROFILE" == "volta-r580" ]]; then
      if (( ACTIVE_MAJOR <= 580 )); then
        log "Compatible R${ACTIVE_MAJOR} driver already active; skipping kernel driver install (use --force to reinstall)."
        NEED_DRIVER=0
      else
        warn "Active NVIDIA driver R${ACTIVE_MAJOR} is too new for Pascal/Volta (requires <= R580 proprietary)."
      fi
    else
      if (( ACTIVE_MAJOR >= 550 )); then
        log "Compatible R${ACTIVE_MAJOR} driver already active; skipping kernel driver install (use --force to reinstall)."
        NEED_DRIVER=0
      fi
    fi
  fi

  if [[ "$NEED_DRIVER" == "1" ]]; then
    KREL="$(uname -r)"
    if [[ "$DRY_RUN" == "1" ]] || apt_pkg_available "linux-headers-${KREL}"; then
      log "Ensuring kernel headers for DKMS: linux-headers-${KREL}"
      run_cmd apt-get install "${APT_OPTS[@]}" "linux-headers-${KREL}" || warn "Could not install linux-headers-${KREL}"
    fi

    if [[ "$DRIVER_PROFILE" == "pascal-r580" || "$DRIVER_PROFILE" == "volta-r580" ]]; then
      log "Installing legacy R580 proprietary NVIDIA driver for ${DRIVER_PROFILE}..."
      if [[ "$DRY_RUN" == "1" ]] || apt_pkg_available "nvidia-driver-pinning-580"; then
        run_cmd apt-get install "${APT_OPTS[@]}" nvidia-driver-pinning-580
      fi
      if [[ "$DRY_RUN" == "1" ]] || apt_pkg_available "cuda-drivers-580"; then
        run_cmd apt-get install "${APT_OPTS[@]}" cuda-drivers-580
      elif apt_pkg_available "nvidia-driver-580"; then
        run_cmd apt-get install "${APT_OPTS[@]}" nvidia-driver-580
      else
        run_cmd apt-get install "${APT_OPTS[@]}" nvidia-driver
      fi
    else
      log "Installing open-kernel NVIDIA driver for ${DRIVER_PROFILE}..."
      if [[ "$DRY_RUN" == "1" ]] || (apt_pkg_available "nvidia-kernel-open-dkms" && apt_pkg_available "nvidia-driver-cuda"); then
        run_cmd apt-get install "${APT_OPTS[@]}" nvidia-kernel-open-dkms nvidia-driver-cuda
      elif apt_pkg_available "nvidia-open"; then
        run_cmd apt-get install "${APT_OPTS[@]}" nvidia-open
      else
        run_cmd apt-get install "${APT_OPTS[@]}" nvidia-kernel-open-dkms
      fi
    fi
  fi
fi

# 2. Userspace CUDA runtime (libcublas) required by smooth-radiance-cuda.
if [[ "$DRIVER_PROFILE" == "pascal-r580" || "$DRIVER_PROFILE" == "volta-r580" ]]; then
  if [[ "$DRY_RUN" == "1" ]] || apt_pkg_available "libcublas-12-9"; then
    log "Ensuring CUDA 12.9 userspace runtime (libcublas-12-9)..."
    run_cmd apt-get install "${APT_OPTS[@]}" libcublas-12-9
  fi
else
  if [[ "$DRY_RUN" == "1" ]] || apt_pkg_available "libcublas-13-5"; then
    log "Ensuring CUDA 13.5 userspace runtime (libcublas-13-5)..."
    run_cmd apt-get install "${APT_OPTS[@]}" libcublas-13-5
  elif apt_pkg_available "libcublas-12-9"; then
    log "Ensuring CUDA 12.9 userspace runtime (libcublas-12-9)..."
    run_cmd apt-get install "${APT_OPTS[@]}" libcublas-12-9
  fi
fi

# 3. Install smooth-radiance-cuda when available from SmoothAPT.
if [[ "$NO_RADIANCE" != "1" ]]; then
  if [[ "$DRY_RUN" == "1" ]] || apt_pkg_available "smooth-radiance-cuda"; then
    log "Installing smooth-radiance-cuda..."
    run_cmd apt-get install "${APT_OPTS[@]}" smooth-radiance-cuda || warn "smooth-radiance-cuda install failed; continuing"
  else
    log "smooth-radiance-cuda not yet published in configured APT repos; skipping."
  fi
fi

log "NVIDIA setup complete (profile=${DRIVER_PROFILE})."
