# SmoothLLM firstboot extension — sourced by smoothiso/firstboot.sh.
# Runs once on the first boot after the installer has finished. Inherits
# set -euo pipefail from the parent script.

# Generate self-signed TLS certificate referenced by nginx.
TLS_DIR="/etc/smoothllm/tls"
mkdir -p "$TLS_DIR"
if [ ! -f "$TLS_DIR/cert.pem" ]; then
    HOST=$(hostname)
    openssl req -x509 -nodes \
        -days 3650 \
        -newkey rsa:2048 \
        -keyout "$TLS_DIR/key.pem" \
        -out "$TLS_DIR/cert.pem" \
        -subj "/CN=${HOST}/O=SmoothLLM" \
        -addext "subjectAltName=DNS:${HOST},DNS:localhost,IP:127.0.0.1" \
        2>/dev/null
    chmod 600 "$TLS_DIR/key.pem"
    chmod 644 "$TLS_DIR/cert.pem"
fi

# Ensure first non-root user (UID >= 1000) has sudo + render + video access.
FIRST_USER="$(awk -F: '$3 >= 1000 && $3 < 60000 && $1 != "nobody" {print $3 ":" $1}' /etc/passwd | sort -n | head -n 1 | cut -d: -f2)"
if [ -n "$FIRST_USER" ]; then
    usermod -aG sudo,render,video "$FIRST_USER" 2>/dev/null || true
fi

# Fetch archive keyrings (smoothapt + AMD ROCm) when network is available.
if [ -x /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh ]; then
    /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh || true
fi
if [ -x /usr/share/smoothllm/scripts/setup-rocm-keyring.sh ]; then
    /usr/share/smoothllm/scripts/setup-rocm-keyring.sh || true
fi

# Start smoothllm-admin and nginx (TLS cert now exists).
systemctl enable smoothllm-admin.service 2>/dev/null || true
systemctl --no-block restart smoothllm-admin.service 2>/dev/null || true
systemctl enable nginx.service 2>/dev/null || true
systemctl --no-block restart nginx.service 2>/dev/null || true
