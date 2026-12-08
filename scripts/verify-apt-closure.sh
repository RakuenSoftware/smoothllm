#!/usr/bin/env bash
# Non-destructive APT dependency closure and pinning verification for SmoothLLM Milestone 0.1.
# Implements the protocol in docs/BUILD-PACKAGING-RESEARCH.md using a throwaway APT state
# and an empty dpkg status file so host packages are never modified.
#
# Requires: Debian/Ubuntu host or container with apt-get, apt-cache, dpkg, curl, gpg,
#           and /usr/share/keyrings/debian-archive-keyring.gpg.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

for bin in apt-get apt-cache dpkg curl gpg; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "ERROR: required tool '$bin' not found (run inside a debian:trixie container)" >&2
    exit 2
  fi
done

DEBIAN_KEYRING="${DEBIAN_KEYRING:-/usr/share/keyrings/debian-archive-keyring.gpg}"
if [[ ! -r "$DEBIAN_KEYRING" ]]; then
  echo "ERROR: Debian archive keyring not found at $DEBIAN_KEYRING" >&2
  exit 2
fi

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

mkdir -p \
  "${WORKDIR}/etc/apt/sources.list.d" \
  "${WORKDIR}/etc/apt/preferences.d" \
  "${WORKDIR}/var/lib/apt/lists/partial" \
  "${WORKDIR}/var/cache/apt/archives/partial" \
  "${WORKDIR}/var/lib/dpkg" \
  "${WORKDIR}/keyrings"

: > "${WORKDIR}/var/lib/dpkg/status"
: > "${WORKDIR}/etc/apt/sources.list"

ROCM_KEYRING="${WORKDIR}/keyrings/amd-rocm-archive-keyring.gpg"
if [[ -r /usr/share/keyrings/amd-rocm-archive-keyring.gpg ]]; then
  cp /usr/share/keyrings/amd-rocm-archive-keyring.gpg "$ROCM_KEYRING"
else
  echo "==> Fetching AMD ROCm Debian 13 archive signing key..."
  curl -fsSL https://stable.repo.amd.com/rocm/gpg/packages.gpg \
    | gpg --dearmor --output "$ROCM_KEYRING"
fi

cat > "${WORKDIR}/etc/apt/sources.list.d/debian-trixie.sources" <<EOF
Types: deb
URIs: https://deb.debian.org/debian
Suites: trixie trixie-updates
Components: main non-free-firmware
Architectures: amd64
Signed-By: ${DEBIAN_KEYRING}
EOF

sed "s|/usr/share/keyrings/debian-archive-keyring.gpg|${DEBIAN_KEYRING}|g" \
  "${REPO_ROOT}/packaging/apt/smoothllm-backports.sources" \
  > "${WORKDIR}/etc/apt/sources.list.d/smoothllm-backports.sources"

sed "s|/usr/share/keyrings/amd-rocm-archive-keyring.gpg|${ROCM_KEYRING}|g" \
  "${REPO_ROOT}/packaging/apt/smoothllm-rocm.sources" \
  > "${WORKDIR}/etc/apt/sources.list.d/smoothllm-rocm.sources"

cp "${REPO_ROOT}/packaging/apt/90-smoothllm-pins.pref" \
  "${WORKDIR}/etc/apt/preferences.d/90-smoothllm-pins.pref"

APT_OPTS=(
  -o "APT::Architecture=amd64"
  -o "Dir::Etc::sourcelist=${WORKDIR}/etc/apt/sources.list"
  -o "Dir::Etc::sourceparts=${WORKDIR}/etc/apt/sources.list.d"
  -o "Dir::Etc::preferences=${WORKDIR}/etc/apt/preferences"
  -o "Dir::Etc::preferencesparts=${WORKDIR}/etc/apt/preferences.d"
  -o "Dir::State=${WORKDIR}/var/lib/apt"
  -o "Dir::State::status=${WORKDIR}/var/lib/dpkg/status"
  -o "Dir::Cache=${WORKDIR}/var/cache/apt"
)

echo "==> Updating isolated APT indexes..."
apt-get "${APT_OPTS[@]}" update

echo "==> Verifying forbidden packages are pinned out..."
FORBIDDEN=(
  linux-image-smoothkernel
  linux-headers-smoothkernel
  amdgpu-dkms
  amdrocm
  amdrocm-core-sdk
  libamdhip64-5
)
for pkg in "${FORBIDDEN[@]}"; do
  candidate="$(apt-cache "${APT_OPTS[@]}" policy "$pkg" 2>/dev/null | awk '/Candidate:/ {print $2}')"
  echo "  policy ${pkg}: Candidate=${candidate:-<absent>}"
  if [[ -n "$candidate" && "$candidate" != "(none)" ]]; then
    echo "ERROR: forbidden package '${pkg}' has installable candidate '${candidate}'" >&2
    exit 1
  fi
done

echo "==> Verifying Mesa and AMD firmware candidates meet Milestone 0.1 minimums..."
mesa_ver="$(apt-cache "${APT_OPTS[@]}" policy mesa-vulkan-drivers | awk '/Candidate:/ {print $2}')"
fw_ver="$(apt-cache "${APT_OPTS[@]}" policy firmware-amd-graphics | awk '/Candidate:/ {print $2}')"
echo "  mesa-vulkan-drivers:   ${mesa_ver}"
echo "  firmware-amd-graphics: ${fw_ver}"
dpkg --compare-versions "$mesa_ver" ge "26.1.0"
dpkg --compare-versions "$fw_ver" ge "20260916"

simulate_install() {
  local label="$1"
  shift
  echo "==> Simulating install: ${label} ($*)"
  local out
  out="$(apt-get "${APT_OPTS[@]}" -s install --no-install-recommends "$@" 2>&1)"
  if echo "$out" | grep -qE '^Inst (amdgpu-dkms|libamdhip64-5|amdrocm |amdrocm-core-sdk )'; then
    echo "ERROR: simulation '${label}' pulled in a forbidden package:" >&2
    echo "$out" | grep -E '^Inst (amdgpu-dkms|libamdhip64-5|amdrocm |amdrocm-core-sdk )' >&2
    exit 1
  fi
  if echo "$out" | grep -q '^Remv '; then
    echo "ERROR: simulation '${label}' attempted package removals:" >&2
    echo "$out" | grep '^Remv ' >&2
    exit 1
  fi
  local count
  count="$(echo "$out" | grep -c '^Inst ' || true)"
  echo "  OK: ${count} packages resolved cleanly with 0 conflicts and 0 forbidden packages."
}

simulate_install "Vulkan + firmware" mesa-vulkan-drivers libvulkan1 vulkan-tools firmware-amd-graphics
simulate_install "ROCm 10.2 gfx1100 runtime" amdrocm10.2-gfx1100
simulate_install "Combined Vulkan + ROCm 10.2 gfx1100 runtime & SDK" \
  mesa-vulkan-drivers libvulkan1 firmware-amd-graphics amdrocm10.2-gfx1100 amdrocm-core-sdk10.2-gfx1100

echo "==> All SmoothLLM Milestone 0.1 APT closure checks passed."
