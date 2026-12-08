#!/usr/bin/env bash
# Build SmoothLLM's channel packages into packaging/out/.
#
# A channel package adds one vendor apt source with a pinned copy of its
# signing key, plus apt preferences that keep that source from changing
# anything SmoothLLM has not qualified. The vendor packages themselves still
# come straight from the vendor; nothing is mirrored or re-signed.
#
#   smoothllm-rocm-repo      AMD ROCm 10.x, AMD's native Debian 13 repository
#   smoothllm-cuda-repo      NVIDIA CUDA and driver, NVIDIA's debian13 repository
#   smoothllm-mesa-backports Mesa and GPU firmware from trixie-backports
#
# VERSION (default 0.1.0) sets the package version.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="${OUT:-$HERE/out}"
VERSION="${VERSION:-0.1.0}"
MAINTAINER="Rakuen Software <noreply@rakuensoftware.com>"

# The qualified NVIDIA driver branch: driver packages follow point releases
# within it and never move to another branch on their own.
NVIDIA_BRANCH=620

# Fingerprints of the vendor keys shipped in keys/. The build fails if a key
# file holds anything else, so a key can only change in a reviewed commit.
AMD_FPR=D0F004A0025A1145C7807FCD0701EAC4D5E02107
NVIDIA_FPR=02182E60104FCDC26EAE1B8597A5D4CB8793F200

fingerprints() {
    gpg --show-keys --with-colons "$1" 2>/dev/null | awk -F: '$1=="pub"{p=1; next} p&&$1=="fpr"{print $10; p=0}'
}

check_key() {
    local file="$1" want="$2" got
    got="$(fingerprints "$file")"
    if [[ "$got" != "$want" ]]; then
        echo "error: $file: expected primary key $want, found: ${got:-none}" >&2
        exit 1
    fi
}

check_key "$HERE/keys/amd-rocm.gpg" "$AMD_FPR"
check_key "$HERE/keys/nvidia-cuda.gpg" "$NVIDIA_FPR"

rm -rf "$OUT"
mkdir -p "$OUT"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# pkg <name> <description-line> <long-description> <depends> [extra control fields]
# Builds $WORK/<name> (filled in by the caller first) into $OUT.
pkg() {
    local name="$1" short="$2" long="$3" depends="$4" extra="${5:-}"
    local root="$WORK/$name"
    mkdir -p "$root/DEBIAN" "$root/usr/share/doc/$name"
    {
        echo "Package: $name"
        echo "Version: $VERSION"
        echo "Architecture: all"
        echo "Maintainer: $MAINTAINER"
        echo "Section: admin"
        echo "Priority: optional"
        echo "Depends: $depends"
        [[ -n "$extra" ]] && printf '%s\n' "$extra"
        echo "Description: $short"
        printf '%s\n' "$long" | sed 's/^/ /'
    } > "$root/DEBIAN/control"
    (cd "$root" && find etc -type f | sed 's|^|/|' | sort) > "$root/DEBIAN/conffiles"
    [[ -s "$root/DEBIAN/conffiles" ]] || rm "$root/DEBIAN/conffiles"
    printf 'SmoothLLM channel package. See docs/CHANNELS.md in RakuenSoftware/smoothllm.\n' \
        > "$root/usr/share/doc/$name/README"
    find "$root" -type d -exec chmod 755 {} +
    find "$root" -type f -exec chmod 644 {} +
    dpkg-deb --root-owner-group -Zxz -b "$root" "$OUT/${name}_${VERSION}_all.deb" >/dev/null
    echo "built ${name}_${VERSION}_all.deb"
}

# --- AMD ROCm -------------------------------------------------------------
r="$WORK/smoothllm-rocm-repo"
install -D -m 644 "$HERE/keys/amd-rocm.gpg" "$r/usr/share/keyrings/smoothllm-amd-rocm.gpg"
install -d "$r/etc/apt/sources.list.d" "$r/etc/apt/preferences.d"
cat > "$r/etc/apt/sources.list.d/smoothllm-amd-rocm.sources" <<'EOF'
# AMD ROCm, AMD's native Debian 13 repository. Added by smoothllm-rocm-repo.
Types: deb
URIs: https://stable.repo.amd.com/rocm/core/packages/debian13
Suites: stable
Components: main
Architectures: amd64
Signed-By: /usr/share/keyrings/smoothllm-amd-rocm.gpg
EOF
cat > "$r/etc/apt/preferences.d/smoothllm-amd-rocm.pref" <<'EOF'
# Added by smoothllm-rocm-repo.

Explanation: AMD's repository only ever supplies its own amdrocm* packages,
Explanation: even if it someday ships a package Debian also has.
Package: *
Pin: origin stable.repo.amd.com
Pin-Priority: 100

Explanation: The unversioned metapackages (amdrocm, amdrocm-core-sdk, ...) always
Explanation: point at AMD's newest release, which SmoothLLM may not have
Explanation: qualified. Install a versioned package instead.
Explanation: apt uses the first stanza that matches, so this comes first.
Package: /^amdrocm(-[a-z-]+)?$/
Pin: origin stable.repo.amd.com
Pin-Priority: -1

Explanation: Versioned ROCm packages (amdrocm-core-sdk10.2-gfx1100 and so on)
Explanation: install and upgrade normally within their release.
Package: /^amdrocm/
Pin: origin stable.repo.amd.com
Pin-Priority: 500
EOF
pkg smoothllm-rocm-repo "AMD ROCm apt source for SmoothLLM" \
"Adds AMD's native Debian 13 ROCm repository with a pinned copy of its
signing key. AMD's unversioned metapackages, which follow AMD's newest
release, are blocked; install a versioned package such as
amdrocm-core-sdk10.2-gfx1100." \
"ca-certificates"

# --- NVIDIA CUDA ----------------------------------------------------------
n="$WORK/smoothllm-cuda-repo"
install -D -m 644 "$HERE/keys/nvidia-cuda.gpg" "$n/usr/share/keyrings/smoothllm-nvidia-cuda.gpg"
install -d "$n/etc/apt/sources.list.d" "$n/etc/apt/preferences.d"
cat > "$n/etc/apt/sources.list.d/smoothllm-nvidia-cuda.sources" <<'EOF'
# NVIDIA CUDA and driver, NVIDIA's Debian 13 repository. Added by smoothllm-cuda-repo.
Types: deb
URIs: https://developer.download.nvidia.com/compute/cuda/repos/debian13/x86_64/
Suites: /
Architectures: amd64
Signed-By: /usr/share/keyrings/smoothllm-nvidia-cuda.gpg
EOF
cat > "$n/etc/apt/preferences.d/smoothllm-nvidia-cuda.pref" <<EOF
# Added by smoothllm-cuda-repo.

Explanation: NVIDIA's repository also ships dkms, dh-dkms and other packages
Explanation: Debian has. They must never replace Debian's: dkms also builds
Explanation: ZFS. Packages only NVIDIA has (cuda-toolkit-13-5, ...) still install.
Package: *
Pin: origin developer.download.nvidia.com
Pin-Priority: 100

Explanation: The qualified driver branch, ${NVIDIA_BRANCH}: its point releases
Explanation: install and upgrade; other branches do not.
Package: /^(nvidia|libnvidia|libcuda|libcudadebugger|libnvcuvid|libnvoptix|libegl-nvidia|libgles-nvidia|libglx-nvidia|libgl1-nvidia|xserver-xorg-video-nvidia|firmware-nvidia|libxnvctrl|cuda-drivers)/
Pin: version ${NVIDIA_BRANCH}.*
Pin-Priority: 600
EOF
pkg smoothllm-cuda-repo "NVIDIA CUDA apt source for SmoothLLM" \
"Adds NVIDIA's Debian 13 CUDA repository with a pinned copy of its signing
key. Driver packages are held to the qualified branch (${NVIDIA_BRANCH}), and
packages Debian also ships, such as dkms, stay Debian's. Install versioned
toolkits (cuda-toolkit-13-5), never the unversioned cuda metapackage." \
"ca-certificates" "Conflicts: cuda-keyring"

# --- Mesa from trixie-backports -------------------------------------------
m="$WORK/smoothllm-mesa-backports"
install -d "$m/etc/apt/sources.list.d" "$m/etc/apt/preferences.d"
cat > "$m/etc/apt/sources.list.d/smoothllm-trixie-backports.sources" <<'EOF'
# trixie-backports, for current Mesa and GPU firmware. Added by smoothllm-mesa-backports.
Types: deb
URIs: http://deb.debian.org/debian
Suites: trixie-backports
Components: main non-free-firmware
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
EOF
cat > "$m/etc/apt/preferences.d/smoothllm-mesa-backports.pref" <<'EOF'
# Added by smoothllm-mesa-backports.

Explanation: Mesa (RADV, radeonsi, ...) and GPU firmware follow trixie-backports.
Explanation: Everything else from backports keeps Debian's default priority (100)
Explanation: and is only installed on request.
Package: src:mesa src:firmware-nonfree
Pin: release n=trixie-backports
Pin-Priority: 500
EOF
pkg smoothllm-mesa-backports "Current Mesa and GPU firmware for SmoothLLM" \
"Adds trixie-backports and makes Mesa and the GPU firmware (firmware-nonfree)
follow it, so Vulkan drivers and firmware stay current. Nothing else is
taken from backports unless requested." \
"debian-archive-keyring"
