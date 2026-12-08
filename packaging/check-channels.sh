#!/usr/bin/env bash
# Install the channel packages from packaging/out/ on a Debian 13 system
# (a throwaway container: needs root, changes apt configuration) and check
# what apt would install from each channel.
#
#   docker run --rm -v "$PWD/packaging:/p:ro" debian:trixie bash /p/check-channels.sh
#
# Network access to Debian, AMD and NVIDIA is required: the checks are about
# the vendors' real, current repositories.
set -euo pipefail
OUT="${OUT:-$(cd "$(dirname "$0")" && pwd)/out}"
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8

fail=0
pass() { echo "ok    $*"; }
bad()  { echo "FAIL  $*"; fail=1; }

apt-get -qq update
apt-get -qq install -y --no-install-recommends ca-certificates >/dev/null
apt-get -qq install -y --no-install-recommends "$OUT"/*.deb >/dev/null

# apt must accept every source and preference file without warnings.
if apt-get update 2>&1 | tee /tmp/update.log | grep -E '^(W|E|Err):'; then
    bad "apt-get update reported warnings or errors"
else
    pass "apt-get update is clean"
fi

candidate() { apt-cache policy "$1" | awk '/Candidate:/{print $2}'; }

# expect <package> <extended regex for the candidate> <why>
expect() {
    local c
    c="$(candidate "$1")"
    if [[ "$c" =~ $2 ]]; then pass "$1 -> $c ($3)"; else bad "$1 -> ${c:-none}, wanted /$2/ ($3)"; fi
}

expect amdrocm-core-sdk              '^\(none\)$'         'unversioned ROCm metapackage blocked'
expect amdrocm                       '^\(none\)$'         'unversioned ROCm metapackage blocked'
expect amdrocm-core-sdk10.2-gfx1100  '^10\.2\.'           'versioned ROCm installs'
expect amdrocm10.2-gfx1100           '^10\.2\.'           'versioned ROCm runtime installs'
expect dkms                          'deb13'              "Debian's dkms, not NVIDIA's"
expect dh-dkms                       'deb13|^[0-9.]+-[0-9]+$' "Debian's dh-dkms"
expect nvidia-kernel-open-dkms       '^620\.'             'qualified driver branch'
expect nvidia-open                   '^620\.'             'qualified driver branch'
expect libcuda1                      '^620\.'             'driver userspace on the same branch'
expect cuda-toolkit-13-5             '^13\.5\.'           'NVIDIA-only package installs'
expect mesa-vulkan-drivers           '~bpo13'             'Mesa follows backports'
expect libgl1-mesa-dri               '~bpo13'             'all of Mesa follows backports'
expect firmware-amd-graphics         '~bpo13'             'GPU firmware follows backports'
expect linux-image-amd64             '^[^~]*$'            'other backports packages stay on request only'

# The whole stack must resolve together, with dkms from Debian.
if apt-get -s install --no-install-recommends amdrocm-core-sdk10.2-gfx1100 \
        nvidia-kernel-open-dkms cuda-toolkit-13-5 mesa-vulkan-drivers \
        firmware-amd-graphics > /tmp/sim.log 2>&1; then
    pass "ROCm, CUDA, NVIDIA DKMS and Mesa resolve together ($(grep -c '^Inst' /tmp/sim.log) packages)"
    if grep -E '^Inst dkms ' /tmp/sim.log | grep -q 'NVIDIA\|cuda'; then
        bad "the simulation takes dkms from NVIDIA: $(grep -E '^Inst dkms ' /tmp/sim.log)"
    else
        pass "simulation installs $(grep -E '^Inst dkms ' /tmp/sim.log | cut -d' ' -f2-4)"
    fi
else
    bad "the stack does not resolve:"; tail -20 /tmp/sim.log
fi

exit "$fail"
