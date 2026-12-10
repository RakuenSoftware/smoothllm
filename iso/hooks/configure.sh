# SmoothLLM configure hook — sourced by smoothiso/installer.sh configure_system.
# Configures smoothllm-admin, nginx HTTPS reverse proxy (ports 443 + 80 redirect),
# TuneD, admin/sudo/render group memberships, and SmoothLLM login branding.
# $TARGET is the installed system chroot. Helper functions (ui_status) are
# available from installer.sh.

ui_status "Configuring system" "Configuring SmoothLLM admin service and web UI." 4 6

mkdir -p "$TARGET/etc/smoothllm/tls" "$TARGET/var/lib/smoothllm/benchmarks"
chmod 750 "$TARGET/var/lib/smoothllm"

# Keep smoothllm-admin on loopback 127.0.0.1:8420 behind nginx HTTPS (matching
# SmoothNAS tierd on 127.0.0.1:8420 and SmoothRouter routerd on 127.0.0.1:8421).
cat > "$TARGET/etc/default/smoothllm-admin" <<'ENV'
SMOOTHLLM_ADMIN_HOST=127.0.0.1
SMOOTHLLM_ADMIN_PORT=8420
SMOOTHLLM_ADMIN_UI_DIR=/usr/share/smoothllm/ui
ENV

# nginx reverse proxy in front of smoothllm-admin (ports 443 HTTPS + 80 redirect,
# matching SmoothNAS and SmoothRouter and avoiding llama-server's port 8080).
mkdir -p "$TARGET/etc/nginx/sites-available" "$TARGET/etc/nginx/sites-enabled"
cat > "$TARGET/etc/nginx/sites-available/smoothllm" <<'NGINX'
server {
    listen 443 ssl http2;
    listen [::]:443 ssl http2;
    server_name _;

    ssl_certificate     /etc/smoothllm/tls/cert.pem;
    ssl_certificate_key /etc/smoothllm/tls/key.pem;

    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;
    ssl_prefer_server_ciphers on;

    root /usr/share/smoothllm/ui;
    index index.html;

    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options DENY always;
    add_header Referrer-Policy no-referrer always;

    location /api/v1/ {
        proxy_pass http://127.0.0.1:8420;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 30s;
    }

    location / {
        try_files $uri $uri/ /index.html;
    }
}

server {
    listen 80;
    listen [::]:80;
    server_name _;
    return 301 https://$host$request_uri;
}
NGINX
chroot "$TARGET" ln -sf /etc/nginx/sites-available/smoothllm /etc/nginx/sites-enabled/smoothllm
chroot "$TARGET" rm -f /etc/nginx/sites-enabled/default

# Ensure the admin / first non-root user has sudo and GPU compute device access.
chroot "$TARGET" groupadd --system --force sudo 2>/dev/null || true
chroot "$TARGET" groupadd --system --force render 2>/dev/null || true
chroot "$TARGET" groupadd --system --force video 2>/dev/null || true
if chroot "$TARGET" id admin >/dev/null 2>&1; then
    chroot "$TARGET" usermod --append --groups sudo,render,video admin 2>/dev/null || true
fi

# Enable SmoothLLM services. nginx starts in firstboot once TLS certs exist.
chroot "$TARGET" systemctl enable smoothllm-admin.service 2>/dev/null || true
chroot "$TARGET" systemctl enable tuned.service 2>/dev/null || true
chroot "$TARGET" systemctl enable nginx.service 2>/dev/null || true

# SmoothLLM console and SSH login branding.
cat > "$TARGET/etc/issue" <<EOF
SmoothLLM ${VERSION:-0.1.0} (Debian Trixie + SmoothKernel) \n \l

Admin Web UI: https://\4
Diagnostics:  smoothllm-diag inspect

EOF

cat > "$TARGET/etc/motd" <<EOF

Welcome to SmoothLLM ${VERSION:-0.1.0} (Debian Trixie + SmoothKernel)
  Admin Web UI: https://<host-ip>  (HTTP on port 80 redirects to HTTPS)
  Diagnostics:  smoothllm-diag inspect

EOF
