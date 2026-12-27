# SmoothLLM configure hook — sourced by smoothiso/installer.sh configure_system.
# Shared nginx HTTPS (443 + 80 redirect), admin groups (sudo,render,video), and
# Smooth* branding are handled by smoothiso via iso/product.env.

ui_status "Configuring system" "Configuring SmoothLLM admin, hostctl, nginx SSE, and TuneD." 4 6

mkdir -p "$TARGET/var/lib/smoothllm/benchmarks" \
    "$TARGET/var/lib/smoothllm/cache/mesa" \
    "$TARGET/var/lib/smoothllm/cache/comgr" \
    "$TARGET/var/lib/smoothllm/cache/cuda"
# 0751 preserves traversal for smoothllm-aimee-native into its 0700 subdirectories
# without allowing directory listing or reading state.db (matches smoothllm-tools.postinst).
chmod 0751 "$TARGET/var/lib/smoothllm"
chmod 0750 "$TARGET/var/lib/smoothllm/benchmarks" "$TARGET/var/lib/smoothllm/cache" \
    "$TARGET/var/lib/smoothllm/cache/mesa" "$TARGET/var/lib/smoothllm/cache/comgr" \
    "$TARGET/var/lib/smoothllm/cache/cuda"

cat > "$TARGET/etc/default/smoothllm-admin" <<'ENV'
SMOOTHLLM_ADMIN_HOST=127.0.0.1
SMOOTHLLM_ADMIN_PORT=8420
SMOOTHLLM_ADMIN_UI_DIR=/usr/share/smoothllm/ui
SMOOTHLLM_STATE_DB=/var/lib/smoothllm/state.db
SMOOTHLLM_HOSTCTL_SOCKET=/run/smoothllm/hostctl.sock
SMOOTHLLM_ADMIN_EXTRA_ARGS=--allow-mutations
ENV

# Install SmoothLLM's nginx reverse-proxy template (with unbuffered SSE streaming for
# /api/v1/events & /api/v1/operations/*/logs plus /fallback/ recovery UI; ADR-0001 / ADR-0005).
if [ -f "$TARGET/usr/share/doc/smoothllm-tools/examples/smoothllm-admin.conf" ] && [ -d "$TARGET/etc/nginx/sites-available" ]; then
    cp "$TARGET/usr/share/doc/smoothllm-tools/examples/smoothllm-admin.conf" \
        "$TARGET/etc/nginx/sites-available/smoothllm"
    chroot "$TARGET" ln -sf /etc/nginx/sites-available/smoothllm /etc/nginx/sites-enabled/smoothllm 2>/dev/null || true
    chroot "$TARGET" rm -f /etc/nginx/sites-enabled/default 2>/dev/null || true
fi

# Enable IOMMU passthrough (iommu=pt) and AMD OverDrive sysfs (amdgpu.ppfeaturemask=0xffffffff)
# on dedicated bare-metal inference hosts.
# Measured +6.8% to +9.4% multi-GPU TP=2 serving throughput and +7.3% P2P/H2D bandwidth;
# ppfeaturemask unlocks pp_od_clk_voltage for safe SCLK capping and undervolting.
if [ -f "$TARGET/etc/default/grub" ]; then
    GRUB_UPDATED=0
    if ! grep -q 'iommu=pt' "$TARGET/etc/default/grub"; then
        sed -i 's/^GRUB_CMDLINE_LINUX_DEFAULT="\([^"]*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 iommu=pt"/' "$TARGET/etc/default/grub"
        GRUB_UPDATED=1
    fi
    if ! grep -q 'amdgpu.ppfeaturemask=' "$TARGET/etc/default/grub"; then
        sed -i 's/^GRUB_CMDLINE_LINUX_DEFAULT="\([^"]*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 amdgpu.ppfeaturemask=0xffffffff"/' "$TARGET/etc/default/grub"
        GRUB_UPDATED=1
    fi
    if [ "$GRUB_UPDATED" -eq 1 ]; then
        sed -i 's/^GRUB_CMDLINE_LINUX_DEFAULT=" /GRUB_CMDLINE_LINUX_DEFAULT="/' "$TARGET/etc/default/grub"
    fi
    chroot "$TARGET" update-grub 2>/dev/null || true
fi

chroot "$TARGET" systemctl enable smoothllm-hostctl.service 2>/dev/null || true
chroot "$TARGET" systemctl enable smoothllm-admin.service 2>/dev/null || true
chroot "$TARGET" systemctl enable smoothllm-gateway.service 2>/dev/null || true
chroot "$TARGET" systemctl enable smoothllm-power-apply.service 2>/dev/null || true
chroot "$TARGET" systemctl enable tuned.service 2>/dev/null || true
if [ -f "$TARGET/usr/lib/systemd/system/smoothinfer.service" ] && [ -f "$TARGET/etc/default/smoothinfer" ] && [ -x "$TARGET/usr/bin/smoothinfer" ]; then
    chroot "$TARGET" systemctl enable smoothinfer.service 2>/dev/null || true
    if [ -f "$TARGET/usr/lib/systemd/system/aimee-native-smoothinfer.service" ] && [ -x "$TARGET/usr/bin/aimee-native" ]; then
        chroot "$TARGET" systemctl enable aimee-native-smoothinfer.service 2>/dev/null || true
    fi
fi
if [ -f "$TARGET/usr/lib/systemd/system/smoothllm-aimee-server.service" ] && { [ -x "$TARGET/usr/bin/aimee-embedded" ] || [ -x "$TARGET/usr/bin/aimee-server" ]; }; then
    chroot "$TARGET" systemctl enable postgresql.service 2>/dev/null || true
    if [ -x "$TARGET/usr/bin/smoothllm-aimee-configure" ]; then
        chroot "$TARGET" smoothllm-aimee-configure --apply --no-probe >/dev/null 2>&1 || true
    fi
    chroot "$TARGET" systemctl enable smoothllm-aimee-server.service 2>/dev/null || true
fi
