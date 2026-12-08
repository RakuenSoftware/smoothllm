#!/usr/bin/env bash
# smoothiso hook: embed SmoothLLM APT sources, pins, udev rules, tuples, and CLI into target rootfs.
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
  "${TARGET_ROOT}/usr/share/smoothllm/ui" \
  "${TARGET_ROOT}/usr/lib/smoothllm"

install -m 0644 "${REPO_ROOT}/packaging/apt/smoothllm-rocm.sources" \
  "${TARGET_ROOT}/etc/apt/sources.list.d/smoothllm-rocm.sources"
install -m 0644 "${REPO_ROOT}/packaging/apt/smoothllm-backports.sources" \
  "${TARGET_ROOT}/etc/apt/sources.list.d/smoothllm-backports.sources"
install -m 0644 "${REPO_ROOT}/packaging/apt/smoothllm-smoothkernel.sources" \
  "${TARGET_ROOT}/etc/apt/sources.list.d/smoothllm-smoothkernel.sources"
install -m 0644 "${REPO_ROOT}/packaging/apt/90-smoothllm-pins.pref" \
  "${TARGET_ROOT}/etc/apt/preferences.d/90-smoothllm-pins.pref"

install -m 0644 "${REPO_ROOT}/packaging/udev/70-smoothllm-compute.rules" \
  "${TARGET_ROOT}/etc/udev/rules.d/70-smoothllm-compute.rules"
install -m 0644 "${REPO_ROOT}/packaging/udev/71-smoothllm-wol.rules" \
  "${TARGET_ROOT}/etc/udev/rules.d/71-smoothllm-wol.rules"
install -m 0644 "${REPO_ROOT}/packaging/power/power.json" \
  "${TARGET_ROOT}/etc/smoothllm/power.json"

install -m 0644 "${REPO_ROOT}"/tuples/*.json \
  "${TARGET_ROOT}/usr/share/smoothllm/tuples/"

install -m 0644 "${REPO_ROOT}"/bench/suites/*.json \
  "${TARGET_ROOT}/usr/share/smoothllm/suites/"

install -m 0644 "${REPO_ROOT}"/ui/* \
  "${TARGET_ROOT}/usr/share/smoothllm/ui/"

install -m 0644 "${REPO_ROOT}/packaging/systemd/smoothllm-admin.service" \
  "${TARGET_ROOT}/usr/lib/systemd/system/smoothllm-admin.service"
install -m 0644 "${REPO_ROOT}/packaging/systemd/smoothllm-sleepd.service" \
  "${TARGET_ROOT}/usr/lib/systemd/system/smoothllm-sleepd.service"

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
