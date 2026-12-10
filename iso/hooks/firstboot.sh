# SmoothLLM firstboot extension — sourced by smoothiso/firstboot.sh.
# Shared TLS cert generation and nginx startup are handled by smoothiso.

# Fetch archive keyrings (smoothapt + AMD ROCm) when network is available.
if [ -x /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh ]; then
    /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh || true
fi
if [ -x /usr/share/smoothllm/scripts/setup-rocm-keyring.sh ]; then
    /usr/share/smoothllm/scripts/setup-rocm-keyring.sh || true
fi

systemctl enable smoothllm-admin.service 2>/dev/null || true
systemctl --no-block restart smoothllm-admin.service 2>/dev/null || true
