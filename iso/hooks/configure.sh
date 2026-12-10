# SmoothLLM configure hook — sourced by smoothiso/installer.sh configure_system.
# Shared nginx HTTPS (443 + 80 redirect), admin groups (sudo,render,video), and
# Smooth* branding are handled by smoothiso via iso/product.env.

ui_status "Configuring system" "Configuring SmoothLLM admin service and TuneD." 4 6

mkdir -p "$TARGET/var/lib/smoothllm/benchmarks"
chmod 750 "$TARGET/var/lib/smoothllm"

cat > "$TARGET/etc/default/smoothllm-admin" <<'ENV'
SMOOTHLLM_ADMIN_HOST=127.0.0.1
SMOOTHLLM_ADMIN_PORT=8420
SMOOTHLLM_ADMIN_UI_DIR=/usr/share/smoothllm/ui
SMOOTHLLM_ADMIN_EXTRA_ARGS=--allow-mutations
ENV

chroot "$TARGET" systemctl enable smoothllm-admin.service 2>/dev/null || true
chroot "$TARGET" systemctl enable tuned.service 2>/dev/null || true
