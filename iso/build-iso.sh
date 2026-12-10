#!/bin/bash
# Build a SmoothLLM installer ISO based on Debian 13 (Trixie) via smoothiso.
#
# Usage: ./iso/build-iso.sh <version>
#
# Wraps the shared RakuenSoftware/smoothiso builder with SmoothLLM-specific
# configuration and hooks under iso/hooks/, matching SmoothNAS and SmoothRouter.
#
# Required sibling repos (override with env vars if checked out elsewhere):
#   ../smoothiso        — shared Debian-installer ISO builder
#   ../smoothkernel     — SmoothKernel .deb artifacts (out/ directory)
#
# Override env vars:
#   SMOOTHISO_DIR       override smoothiso checkout location
#   SMOOTHKERNEL_DIR    override smoothkernel/out directory
#   SMOOTHLLM_DEBS_DIR  directory containing built smoothllm-*.deb packages
#   DEBIAN_MIRROR       Debian mirror URL
#   DEB_ARCH            amd64 (default) or arm64
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
VERSION="${1:?Usage: ./iso/build-iso.sh <version>}"

DEB_ARCH="${DEB_ARCH:-amd64}"
case "$DEB_ARCH" in
    amd64|arm64) ;;
    *) echo "ERROR: unsupported DEB_ARCH '${DEB_ARCH}' (expected amd64 or arm64)" >&2; exit 1 ;;
esac

DEBIAN_MIRROR="${DEBIAN_MIRROR:-http://deb.debian.org/debian}"
DEBIAN_SUITE="${DEBIAN_SUITE:-trixie}"
CACHE_DIR="${PROJECT_DIR}/iso/cache"
WORK_DIR="${PROJECT_DIR}/iso/work"
OUTPUT_DIR="${PROJECT_DIR}/iso/output"
ISO_FILE="${ISO_OUTPUT_FILE:-${OUTPUT_DIR}/smoothllm-${VERSION}-${DEB_ARCH}.iso}"
HOOKS_DIR="${SCRIPT_DIR}/hooks"
SMOOTHISO_DIR="${SMOOTHISO_DIR:-${PROJECT_DIR}/../smoothiso}"
SMOOTHKERNEL_DIR="${SMOOTHKERNEL_DIR:-${PROJECT_DIR}/../smoothkernel/out}"
SMOOTHLLM_DEBS_DIR="${SMOOTHLLM_DEBS_DIR:-${PROJECT_DIR}/release-debs}"

# Packages iso/hooks/packages.sh installs, read from the hook itself so the
# list lives in one place and is resolved into the ISO's offline repository.
SMOOTHLLM_PACKAGES=$(sed -n 's/^SMOOTHLLM_PACKAGES="\(.*\)"$/\1/p' "${HOOKS_DIR}/packages.sh")
if [ -z "$SMOOTHLLM_PACKAGES" ]; then
    echo "ERROR: SMOOTHLLM_PACKAGES not found in ${HOOKS_DIR}/packages.sh" >&2
    exit 1
fi

echo "=== SmoothLLM ISO Builder ${VERSION} (${DEB_ARCH}) ==="
echo "    Output: ${ISO_FILE}"

if [ ! -d "$SMOOTHISO_DIR" ]; then
    echo "ERROR: smoothiso not found at ${SMOOTHISO_DIR}" >&2
    echo "       Set SMOOTHISO_DIR or check out smoothiso next to this repo." >&2
    exit 1
fi
if [ ! -d "$HOOKS_DIR" ]; then
    echo "ERROR: hooks directory not found at ${HOOKS_DIR}" >&2
    exit 1
fi

# Generate a unique temporary unattended credential if none was supplied.
if [ -z "${AUTO_INSTALL_PASSWORD:-}" ]; then
    AUTO_INSTALL_PASSWORD=$(openssl rand -hex 24)
fi
export AUTO_INSTALL_PASSWORD

mkdir -p "${CACHE_DIR}" "${WORK_DIR}" "${OUTPUT_DIR}"

# ---- Locate pinned SmoothKernel artifacts (never unpinned metapackages) ----

pick_artifact() {
    local pattern="$1"
    local exclude="${2:-}"
    local selected=""
    # shellcheck disable=SC2086
    for path in $pattern; do
        [ -f "$path" ] || continue
        [ -n "$exclude" ] && [[ "$path" == *"$exclude"* ]] && continue
        selected="$path"
    done
    [ -n "$selected" ] && { printf '%s\n' "$selected"; return 0; }
    return 1
}

KERNEL_IMAGE_DEB=$(pick_artifact "${SMOOTHKERNEL_DIR}/linux-image-[0-9]*_*_${DEB_ARCH}.deb" "-dbg_") || {
    echo "ERROR: pinned SmoothKernel image .deb not found under ${SMOOTHKERNEL_DIR}" >&2
    exit 1
}
KERNEL_HEADERS_DEB=$(pick_artifact "${SMOOTHKERNEL_DIR}/linux-headers-[0-9]*_*_${DEB_ARCH}.deb") || {
    echo "ERROR: pinned SmoothKernel headers .deb not found under ${SMOOTHKERNEL_DIR}" >&2
    exit 1
}
KERNEL_LIBC_DEB=$(pick_artifact "${SMOOTHKERNEL_DIR}/linux-libc-dev_*_${DEB_ARCH}.deb") || {
    echo "ERROR: SmoothKernel linux-libc-dev .deb not found under ${SMOOTHKERNEL_DIR}" >&2
    exit 1
}

# ---- Locate built SmoothLLM core .deb packages ----

SMOOTHLLM_APT_DEB=$(pick_artifact "${SMOOTHLLM_DEBS_DIR}/smoothllm-apt-config_*.deb") || {
    echo "ERROR: smoothllm-apt-config .deb not found under ${SMOOTHLLM_DEBS_DIR}" >&2
    exit 1
}
SMOOTHLLM_TOOLS_DEB=$(pick_artifact "${SMOOTHLLM_DEBS_DIR}/smoothllm-tools_*.deb") || {
    echo "ERROR: smoothllm-tools .deb not found under ${SMOOTHLLM_DEBS_DIR}" >&2
    exit 1
}
SMOOTHLLM_TUNED_DEB=$(pick_artifact "${SMOOTHLLM_DEBS_DIR}/smoothllm-tuned-profiles_*.deb") || {
    echo "ERROR: smoothllm-tuned-profiles .deb not found under ${SMOOTHLLM_DEBS_DIR}" >&2
    exit 1
}

# ---- Stage payload into a temp dir (embedded in initrd by hooks/embed.sh) ----

payload_dir="$(mktemp -d)"
build_tmp="$(mktemp -d)"
trap 'rm -rf "${payload_dir:-}" "${build_tmp:-}"' EXIT

deb_pool_name() {
    local v
    v=$(dpkg-deb -f "$1" Version)
    printf '%s_%s_%s.deb\n' "$(dpkg-deb -f "$1" Package)" "${v#*:}" "$(dpkg-deb -f "$1" Architecture)"
}

cat > "${payload_dir}/package-manifest" <<EOF
SMOOTHLLM_DEB_ARCH=${DEB_ARCH}
SMOOTHKERNEL_IMAGE_PACKAGE=$(dpkg-deb -f "$KERNEL_IMAGE_DEB" Package)
SMOOTHKERNEL_HEADERS_PACKAGE=$(dpkg-deb -f "$KERNEL_HEADERS_DEB" Package)
SMOOTHKERNEL_LIBC_PACKAGE=$(dpkg-deb -f "$KERNEL_LIBC_DEB" Package)
SMOOTHKERNEL_IMAGE_FILENAME=$(deb_pool_name "$KERNEL_IMAGE_DEB")
SMOOTHKERNEL_HEADERS_FILENAME=$(deb_pool_name "$KERNEL_HEADERS_DEB")
SMOOTHKERNEL_LIBC_FILENAME=$(deb_pool_name "$KERNEL_LIBC_DEB")
EOF

# Keep Debian kernels out of the offline repository so only SmoothKernel ships.
offline_prefs="${build_tmp}/offline-preferences"
cat > "$offline_prefs" <<'PREF'
Package: linux-image-* linux-headers-*
Pin: release o=Debian
Pin-Priority: -1
PREF

GPU_FIRMWARE_PKGS=""
GPU_FIRMWARE_SUBDIRS=""
if [ "$DEB_ARCH" = "amd64" ]; then
    GPU_FIRMWARE_PKGS="firmware-amd-graphics firmware-intel-graphics"
    GPU_FIRMWARE_SUBDIRS="amdgpu i915"
fi

# ---- Invoke shared smoothiso builder ----

echo "  Invoking smoothiso..."
(
    cd "$SMOOTHISO_DIR"
    SMOOTHLLM_PAYLOAD_DIR="$payload_dir" \
    SMOOTHISO_OFFLINE=1 \
    OFFLINE_EXTRA_PACKAGES="zstd xz-utils apt-utils dpkg-dev ${SMOOTHLLM_PACKAGES}" \
    OFFLINE_EXTRA_DEBS="${KERNEL_IMAGE_DEB} ${KERNEL_HEADERS_DEB} ${KERNEL_LIBC_DEB} ${SMOOTHLLM_APT_DEB} ${SMOOTHLLM_TOOLS_DEB} ${SMOOTHLLM_TUNED_DEB}" \
    OFFLINE_APT_PREFERENCES="$offline_prefs" \
    INSTALLER_OPTIONAL_FILESYSTEM_PACKAGES="" \
    INSTALLER_KERNEL_PACKAGES="" \
    INSTALLER_KERNEL_DEB="$KERNEL_IMAGE_DEB" \
    INSTALLER_BROWSER_DEFERRED=1 \
    INSTALLER_GPU_FIRMWARE_PKGS="$GPU_FIRMWARE_PKGS" \
    INSTALLER_GPU_FIRMWARE_SUBDIRS="$GPU_FIRMWARE_SUBDIRS" \
    ARCH="$DEB_ARCH" \
    PRODUCT_NAME="SmoothLLM" \
    PRODUCT_ID="smoothllm" \
    PRODUCT_HOSTNAME="smoothllm" \
    DATA_DIR="/var/lib/smoothllm" \
    TLS_DIR="/etc/smoothllm/tls" \
    HOOKS_DIR="$HOOKS_DIR" \
    CACHE_DIR="$CACHE_DIR" \
    WORK_DIR="$WORK_DIR" \
    ISO_OUTPUT_FILE="$ISO_FILE" \
    VERSION="$VERSION" \
    DEBIAN_MIRROR="$DEBIAN_MIRROR" \
    DEBIAN_SUITE="$DEBIAN_SUITE" \
    BOOT_MENU_TITLE="SmoothLLM Install" \
    ISO_LABEL="SMOOTHLLM" \
    ./build-iso.sh
)
