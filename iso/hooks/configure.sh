# SmoothLLM configure hook — sourced by smoothiso/installer.sh configure_system.
# Shared nginx HTTPS (443 + 80 redirect), admin groups (sudo,render,video), and
# Smooth* branding are handled by smoothiso via iso/product.env.

ui_status "Configuring system" "Configuring SmoothLLM admin, hostctl, and TuneD." 4 6

mkdir -p "$TARGET/var/lib/smoothllm/benchmarks"
# 0751 preserves traversal for smoothllm-aimee-native into its 0700 subdirectories
# without allowing directory listing or reading state.db (matches smoothllm-tools.postinst).
chmod 0751 "$TARGET/var/lib/smoothllm"
chmod 0750 "$TARGET/var/lib/smoothllm/benchmarks"

cat > "$TARGET/etc/default/smoothllm-admin" <<'ENV'
SMOOTHLLM_ADMIN_HOST=127.0.0.1
SMOOTHLLM_ADMIN_PORT=8420
SMOOTHLLM_ADMIN_UI_DIR=/usr/share/smoothllm/ui
SMOOTHLLM_STATE_DB=/var/lib/smoothllm/state.db
SMOOTHLLM_HOSTCTL_SOCKET=/run/smoothllm/hostctl.sock
SMOOTHLLM_ADMIN_EXTRA_ARGS=--allow-mutations
ENV

# Enable IOMMU passthrough (iommu=pt) on dedicated bare-metal inference hosts.
# Measured +6.8% to +9.4% multi-GPU TP=2 serving throughput and +7.3% P2P/H2D bandwidth.
if [ -f "$TARGET/etc/default/grub" ] && ! grep -q 'iommu=pt' "$TARGET/etc/default/grub"; then
    sed -i 's/^GRUB_CMDLINE_LINUX_DEFAULT="\([^"]*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 iommu=pt"/' "$TARGET/etc/default/grub"
    sed -i 's/^GRUB_CMDLINE_LINUX_DEFAULT=" /GRUB_CMDLINE_LINUX_DEFAULT="/' "$TARGET/etc/default/grub"
    chroot "$TARGET" update-grub 2>/dev/null || true
fi

chroot "$TARGET" systemctl enable smoothllm-hostctl.service 2>/dev/null || true
chroot "$TARGET" systemctl enable smoothllm-admin.service 2>/dev/null || true
chroot "$TARGET" systemctl enable tuned.service 2>/dev/null || true
