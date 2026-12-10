# SmoothLLM packages hook — sourced by smoothiso/installer.sh install_packages.
# Runs inside the installer with $TARGET set to the chroot, set -e inherited.
# Helper functions (ui_status, die) are available from installer.sh.
#
# When built with SMOOTHISO_OFFLINE=1, smoothiso mounts the install medium's
# package repository at $SMOOTHISO_OFFLINE_REPO inside the chroot and makes it
# apt's only source for the install.

# SmoothLLM packages. iso/build-iso.sh reads this line to include them (with
# their dependencies) in the ISO's offline repository.
SMOOTHLLM_PACKAGES="sudo nginx openssl tuned python3 ethtool pciutils usbutils numactl hwloc lm-sensors jq curl ca-certificates gnupg openssh-server mesa-vulkan-drivers libvulkan1 vulkan-tools firmware-amd-graphics"

PAYLOAD="${SMOOTHLLM_PAYLOAD:-/smoothllm}"

if [ ! -f "$PAYLOAD/package-manifest" ]; then
    die "Missing $PAYLOAD/package-manifest in installer payload"
fi

# shellcheck disable=SC1091
. "$PAYLOAD/package-manifest"

if [ -z "${SMOOTHKERNEL_IMAGE_PACKAGE:-}" ] || \
   [ -z "${SMOOTHKERNEL_HEADERS_PACKAGE:-}" ] || \
   [ -z "${SMOOTHKERNEL_LIBC_PACKAGE:-}" ] || \
   [ -z "${SMOOTHKERNEL_IMAGE_FILENAME:-}" ] || \
   [ -z "${SMOOTHKERNEL_HEADERS_FILENAME:-}" ] || \
   [ -z "${SMOOTHKERNEL_LIBC_FILENAME:-}" ]; then
    die "SmoothLLM package manifest is incomplete"
fi

# Stage the pinned SmoothKernel packages in a local apt repo on the installed
# system, pinned above Debian. Never install unpinned metapackages.
ui_status "Installing packages" "Staging SmoothKernel packages." 3 6

mkdir -p "$TARGET/opt/smoothllm/repo/pool"

_stage_pkg() {
    local filename="$1"
    if [ -n "${SMOOTHISO_OFFLINE_REPO:-}" ]; then
        cp "$TARGET$SMOOTHISO_OFFLINE_REPO/pool/${filename}" \
           "$TARGET/opt/smoothllm/repo/pool/${filename}" || \
            die "SmoothKernel package ${filename} missing from the install medium"
        return
    fi
    if [ -f "$PAYLOAD/kernel/${filename}" ]; then
        cp "$PAYLOAD/kernel/${filename}" "$TARGET/opt/smoothllm/repo/pool/${filename}"
        return
    fi
    [ -n "${SMOOTHKERNEL_RELEASE_BASE_URL:-}" ] || \
        die "No SmoothKernel source for ${filename} (SMOOTHKERNEL_RELEASE_BASE_URL unset)"
    chroot "$TARGET" curl -fsSL -o "/opt/smoothllm/repo/pool/${filename}" \
        "${SMOOTHKERNEL_RELEASE_BASE_URL}/${filename}" || \
        die "Failed to download ${filename}"
}

_stage_pkg "$SMOOTHKERNEL_IMAGE_FILENAME"
_stage_pkg "$SMOOTHKERNEL_HEADERS_FILENAME"
_stage_pkg "$SMOOTHKERNEL_LIBC_FILENAME"

# Ensure decompressors are present for dpkg-deb/apt-ftparchive.
DEBIAN_FRONTEND=noninteractive chroot "$TARGET" apt-get install -y -qq \
    zstd xz-utils apt-utils dpkg-dev 2>/dev/null || true

chroot "$TARGET" sh -eu -c '
    cd /opt/smoothllm/repo
    if command -v dpkg-scanpackages >/dev/null 2>&1; then
        dpkg-scanpackages --multiversion pool /dev/null > Packages
    elif command -v apt-ftparchive >/dev/null 2>&1; then
        apt-ftparchive packages pool > Packages
    else
        echo "ERROR: neither dpkg-scanpackages nor apt-ftparchive available" >&2
        exit 1
    fi
'

cat > "$TARGET/etc/apt/sources.list.d/smoothllm-local.list" <<'SOURCES'
deb [trusted=yes] file:///opt/smoothllm/repo ./
SOURCES
cat > "$TARGET/etc/apt/preferences.d/smoothllm-kernel" <<'PREF'
Package: linux-image-*-smoothkernel linux-headers-*-smoothkernel linux-libc-dev
Pin: origin ""
Pin-Priority: 1001
PREF
cat > "$TARGET/etc/apt/preferences.d/smoothllm-no-debian-kernel" <<'PREF'
Package: linux-image-* linux-headers-*
Pin: release o=Debian
Pin-Priority: -1
PREF

DEBIAN_FRONTEND=noninteractive chroot "$TARGET" apt-get update -qq

# Install pinned SmoothKernel.
ui_status "Installing packages" "Installing SmoothKernel." 3 6
DEBIAN_FRONTEND=noninteractive chroot "$TARGET" apt-get install -y -qq \
    "$SMOOTHKERNEL_IMAGE_PACKAGE" \
    "$SMOOTHKERNEL_HEADERS_PACKAGE" \
    "$SMOOTHKERNEL_LIBC_PACKAGE"

# Install SmoothLLM base packages (nginx, sudo, Vulkan/RADV, diagnostics, tuned).
ui_status "Installing packages" "Installing SmoothLLM base packages." 3 6
# shellcheck disable=SC2086
DEBIAN_FRONTEND=noninteractive chroot "$TARGET" apt-get install -y -qq --no-install-recommends \
    $SMOOTHLLM_PACKAGES

# Install SmoothLLM core .deb packages (apt-config, tools, tuned-profiles).
ui_status "Installing packages" "Installing SmoothLLM distribution packages." 3 6
DEBIAN_FRONTEND=noninteractive chroot "$TARGET" apt-get install -y -qq --no-install-recommends \
    smoothllm-apt-config \
    smoothllm-tools \
    smoothllm-tuned-profiles
