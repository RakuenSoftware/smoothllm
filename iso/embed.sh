#!/usr/bin/env bash
# smoothiso hook: embed SmoothLLM APT sources, pins, udev rules, tuples, backends,
# systemd units, SmoothGUI/fallback UI assets, and CLI wrappers into target rootfs.
set -euo pipefail

TARGET_ROOT="${1:?usage: embed.sh <target-rootfs>}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

install -d -m 0755 \
  "${TARGET_ROOT}/etc/apt/sources.list.d" \
  "${TARGET_ROOT}/etc/apt/preferences.d" \
  "${TARGET_ROOT}/etc/smoothllm" \
  "${TARGET_ROOT}/etc/udev/rules.d" \
  "${TARGET_ROOT}/usr/lib/systemd/system" \
  "${TARGET_ROOT}/usr/lib/tuned/profiles" \
  "${TARGET_ROOT}/usr/share/smoothllm/tuples" \
  "${TARGET_ROOT}/usr/share/smoothllm/suites" \
  "${TARGET_ROOT}/usr/share/smoothllm/backends" \
  "${TARGET_ROOT}/usr/share/smoothllm/apt/optional" \
  "${TARGET_ROOT}/usr/share/smoothllm/scripts" \
  "${TARGET_ROOT}/usr/share/keyrings" \
  "${TARGET_ROOT}/usr/share/smoothllm/ui" \
  "${TARGET_ROOT}/usr/share/smoothllm/ui-fallback" \
  "${TARGET_ROOT}/usr/lib/smoothllm"

install -m 0644 "${REPO_ROOT}/packaging/apt/smoothllm-rocm.sources" \
  "${TARGET_ROOT}/etc/apt/sources.list.d/smoothllm-rocm.sources"
install -m 0644 "${REPO_ROOT}/packaging/apt/smoothllm-backports.sources" \
  "${TARGET_ROOT}/etc/apt/sources.list.d/smoothllm-backports.sources"
install -m 0644 "${REPO_ROOT}/packaging/apt/smoothllm-smoothkernel.sources" \
  "${TARGET_ROOT}/etc/apt/sources.list.d/smoothllm-smoothkernel.sources"
install -m 0644 "${REPO_ROOT}/packaging/apt/90-smoothllm-pins.pref" \
  "${TARGET_ROOT}/etc/apt/preferences.d/90-smoothllm-pins.pref"

# Stage optional NVIDIA APT profiles, keyring, and hardware-gated setup script.
# Never activated into /etc/apt/ unless NVIDIA PCI hardware is detected at runtime.
install -m 0644 "${REPO_ROOT}/packaging/apt/smoothllm-nvidia-cuda.sources" \
  "${TARGET_ROOT}/usr/share/smoothllm/apt/optional/smoothllm-nvidia-cuda.sources"
install -m 0644 "${REPO_ROOT}/packaging/apt/91-smoothllm-nvidia-pins.pref" \
  "${TARGET_ROOT}/usr/share/smoothllm/apt/optional/91-smoothllm-nvidia-pins.pref"
install -m 0644 "${REPO_ROOT}/packaging/apt/smoothllm-nvidia-cuda-pascal.sources" \
  "${TARGET_ROOT}/usr/share/smoothllm/apt/optional/smoothllm-nvidia-cuda-pascal.sources"
install -m 0644 "${REPO_ROOT}/packaging/apt/91-smoothllm-nvidia-pascal-pins.pref" \
  "${TARGET_ROOT}/usr/share/smoothllm/apt/optional/91-smoothllm-nvidia-pascal-pins.pref"
install -m 0644 "${REPO_ROOT}/packaging/keys/nvidia-cuda.gpg" \
  "${TARGET_ROOT}/usr/share/keyrings/cuda-archive-keyring.gpg"
install -m 0755 "${REPO_ROOT}/scripts/setup-nvidia-drivers.sh" \
  "${TARGET_ROOT}/usr/share/smoothllm/scripts/setup-nvidia-drivers.sh"

install -m 0644 "${REPO_ROOT}/packaging/udev/70-smoothllm-compute.rules" \
  "${TARGET_ROOT}/etc/udev/rules.d/70-smoothllm-compute.rules"
install -m 0644 "${REPO_ROOT}/packaging/udev/71-smoothllm-wol.rules" \
  "${TARGET_ROOT}/etc/udev/rules.d/71-smoothllm-wol.rules"
install -m 0644 "${REPO_ROOT}/packaging/udev/72-smoothllm-nvme.rules" \
  "${TARGET_ROOT}/etc/udev/rules.d/72-smoothllm-nvme.rules"
install -d -m 0755 "${TARGET_ROOT}/etc/sysctl.d" "${TARGET_ROOT}/etc/profile.d"
install -m 0644 "${REPO_ROOT}/packaging/sysctl/98-smoothllm-inference.conf" \
  "${TARGET_ROOT}/etc/sysctl.d/98-smoothllm-inference.conf"
install -m 0644 "${REPO_ROOT}/packaging/profile.d/smoothllm-aimee.sh" \
  "${TARGET_ROOT}/etc/profile.d/smoothllm-aimee.sh"
install -m 0644 "${REPO_ROOT}/packaging/power/power.json" \
  "${TARGET_ROOT}/etc/smoothllm/power.json"

install -m 0644 "${REPO_ROOT}"/tuples/*.json \
  "${TARGET_ROOT}/usr/share/smoothllm/tuples/"

install -m 0644 "${REPO_ROOT}"/bench/suites/*.json \
  "${TARGET_ROOT}/usr/share/smoothllm/suites/"

install -m 0644 "${REPO_ROOT}"/packaging/backends/*.json \
  "${TARGET_ROOT}/usr/share/smoothllm/backends/"

# Always ship the zero-Node emergency recovery UI at ui-fallback (ADR-0003 / ADR-0005).
install -m 0644 "${REPO_ROOT}"/ui/* \
  "${TARGET_ROOT}/usr/share/smoothllm/ui-fallback/"

# Install compiled SmoothGUI at /usr/share/smoothllm/ui when built; otherwise fall back safely.
if [[ -f "${REPO_ROOT}/ui-smoothgui/dist/index.html" ]]; then
  cp -a "${REPO_ROOT}/ui-smoothgui/dist/." "${TARGET_ROOT}/usr/share/smoothllm/ui/"
else
  install -m 0644 "${REPO_ROOT}"/ui/* \
    "${TARGET_ROOT}/usr/share/smoothllm/ui/"
fi

for unit in \
  smoothllm-hostctl.service \
  smoothllm-admin.service \
  smoothllm-gateway.service \
  smoothllm-deploy@.service \
  smoothinfer.service \
  aimee-native-smoothinfer.service \
  smoothllm-aimee-native@.service \
  smoothllm-aimee-server.service \
  smoothllm-sleepd.service; do
  install -m 0644 "${REPO_ROOT}/packaging/systemd/${unit}" \
    "${TARGET_ROOT}/usr/lib/systemd/system/${unit}"
done

cp -a "${REPO_ROOT}/packaging/tuned/profiles/." "${TARGET_ROOT}/usr/lib/tuned/profiles/"

cp -a "${REPO_ROOT}/src/smoothllm" "${TARGET_ROOT}/usr/lib/smoothllm/"

install -d -m 0755 "${TARGET_ROOT}/usr/local/bin"
cat > "${TARGET_ROOT}/usr/local/bin/smoothllm-diag" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/smoothllm${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m smoothllm.diag_cli "$@"
EOF
chmod 0755 "${TARGET_ROOT}/usr/local/bin/smoothllm-diag"

cat > "${TARGET_ROOT}/usr/local/bin/smoothllm-bench" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/smoothllm${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m smoothllm.bench_cli "$@"
EOF
chmod 0755 "${TARGET_ROOT}/usr/local/bin/smoothllm-bench"

cat > "${TARGET_ROOT}/usr/local/bin/smoothllm-admin" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/smoothllm${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m smoothllm.admin_cli "$@"
EOF
chmod 0755 "${TARGET_ROOT}/usr/local/bin/smoothllm-admin"

cat > "${TARGET_ROOT}/usr/local/bin/smoothllm-hostctl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/smoothllm${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m smoothllm.hostctl "$@"
EOF
chmod 0755 "${TARGET_ROOT}/usr/local/bin/smoothllm-hostctl"

cat > "${TARGET_ROOT}/usr/local/bin/smoothllm-power" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/smoothllm${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m smoothllm.power_cli "$@"
EOF
chmod 0755 "${TARGET_ROOT}/usr/local/bin/smoothllm-power"

cat > "${TARGET_ROOT}/usr/local/bin/smoothllm-wake" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/smoothllm${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m smoothllm.wake_cli "$@"
EOF
chmod 0755 "${TARGET_ROOT}/usr/local/bin/smoothllm-wake"

cat > "${TARGET_ROOT}/usr/local/bin/smoothllm-gateway" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/smoothllm${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m smoothllm.gateway_cli "$@"
EOF
chmod 0755 "${TARGET_ROOT}/usr/local/bin/smoothllm-gateway"

cat > "${TARGET_ROOT}/usr/local/bin/smoothllm-ctl" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/smoothllm${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m smoothllm.ctl_cli "$@"
EOF
chmod 0755 "${TARGET_ROOT}/usr/local/bin/smoothllm-ctl"

cat > "${TARGET_ROOT}/usr/local/bin/smoothllm-aimee-configure" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/smoothllm${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m smoothllm.aimee_embedded "$@"
EOF
chmod 0755 "${TARGET_ROOT}/usr/local/bin/smoothllm-aimee-configure"
