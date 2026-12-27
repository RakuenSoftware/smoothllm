# SmoothLLM firstboot extension — sourced by smoothiso/firstboot.sh.
# Shared TLS cert generation and nginx startup are handled by smoothiso.

# Fetch archive keyrings (smoothapt + AMD ROCm) when network is available.
if [ -x /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh ]; then
    /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh || true
fi
if [ -x /usr/share/smoothllm/scripts/setup-rocm-keyring.sh ]; then
    /usr/share/smoothllm/scripts/setup-rocm-keyring.sh || true
fi

# Upgrade Mesa Vulkan and AMD firmware from trixie-backports (pinned at 600)
# so fresh bare-metal installs pass the qualified 0.1-gfx1100 gate out of the box.
if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update -qq 2>/dev/null || true
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        mesa-vulkan-drivers firmware-amd-graphics 2>/dev/null || true
fi

# Hardware-gated NVIDIA driver + CUDA runtime setup (clean no-op on AMD/CPU hosts;
# selects legacy R580 proprietary for Pascal or nvidia-open for Turing–Blackwell).
if [ -x /usr/share/smoothllm/scripts/setup-nvidia-drivers.sh ]; then
    /usr/share/smoothllm/scripts/setup-nvidia-drivers.sh --yes || true
fi

# Activate measured smoothllm-performance TuneD profile (+1.21% tg128 >2 sigma).
if command -v tuned-adm >/dev/null 2>&1; then
    tuned-adm profile smoothllm-performance 2>/dev/null || true
fi

systemctl enable smoothllm-hostctl.service 2>/dev/null || true
systemctl --no-block restart smoothllm-hostctl.service 2>/dev/null || true
systemctl enable smoothllm-admin.service 2>/dev/null || true
systemctl --no-block restart smoothllm-admin.service 2>/dev/null || true
systemctl enable smoothllm-gateway.service 2>/dev/null || true
systemctl --no-block restart smoothllm-gateway.service 2>/dev/null || true
if [ -f /usr/lib/systemd/system/smoothllm-aimee-server.service ] && { [ -x /usr/bin/aimee-embedded ] || [ -x /usr/bin/aimee-embedded-entrypoint ] || command -v aimee-server >/dev/null 2>&1; }; then
    if command -v smoothllm-aimee-configure >/dev/null 2>&1; then
        smoothllm-aimee-configure --apply >/dev/null 2>&1 || true
    fi
    systemctl enable smoothllm-aimee-server.service 2>/dev/null || true
    systemctl --no-block restart smoothllm-aimee-server.service 2>/dev/null || true
fi
if [ -f /usr/lib/systemd/system/smoothinfer.service ] && [ -f /etc/default/smoothinfer ] && [ -x /usr/bin/smoothinfer ]; then
    systemctl enable smoothinfer.service 2>/dev/null || true
    systemctl --no-block restart smoothinfer.service 2>/dev/null || true
    if [ -f /usr/lib/systemd/system/aimee-native-smoothinfer.service ] && [ -x /usr/bin/aimee-native ]; then
        systemctl enable aimee-native-smoothinfer.service 2>/dev/null || true
        systemctl --no-block restart aimee-native-smoothinfer.service 2>/dev/null || true
    fi
fi
