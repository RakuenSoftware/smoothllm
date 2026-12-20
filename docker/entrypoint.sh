#!/usr/bin/env bash
# SmoothLLM container entrypoint:
# - Generates a self-signed TLS certificate on first start if none is mounted
# - Optionally provisions an initial SmoothGUI admin user via env vars
# - Starts smoothllm-admin (127.0.0.1:8420), smoothllm-gateway (127.0.0.1:8421),
#   and nginx TLS reverse proxy (:80/:443)
set -euo pipefail

STATE_DB="${SMOOTHLLM_STATE_DB:-/var/lib/smoothllm/state.db}"
TLS_DIR="${SMOOTHLLM_TLS_DIR:-/etc/smoothllm/tls}"
UI_DIR="${SMOOTHLLM_UI_DIR:-/usr/share/smoothllm/ui}"
ALLOW_MUTATIONS="${SMOOTHLLM_ALLOW_MUTATIONS:-1}"
DISABLE_NGINX="${SMOOTHLLM_DISABLE_NGINX:-0}"

mkdir -p /var/lib/smoothllm/models /var/lib/smoothllm/artifacts /var/lib/smoothllm/snapshots \
         "${TLS_DIR}" /etc/smoothllm/deployments /run/smoothllm

# 1. Ensure self-signed TLS cert exists for nginx HTTPS
if [[ "${DISABLE_NGINX}" != "1" ]]; then
  if [[ ! -f "${TLS_DIR}/cert.pem" || ! -f "${TLS_DIR}/key.pem" ]]; then
    echo "==> Generating self-signed TLS certificate in ${TLS_DIR}..."
    openssl req -x509 -newkey rsa:2048 -nodes \
      -keyout "${TLS_DIR}/key.pem" \
      -out "${TLS_DIR}/cert.pem" \
      -days 825 \
      -subj "/CN=smoothllm" >/dev/null 2>&1
    chmod 0600 "${TLS_DIR}/key.pem"
    chmod 0644 "${TLS_DIR}/cert.pem"
  fi
fi

# 2. Optional first-boot admin user provisioning (never prints password)
if [[ -n "${SMOOTHLLM_INIT_USER:-}" && -n "${SMOOTHLLM_INIT_PASSWORD:-}" ]]; then
  echo "==> Ensuring SmoothGUI admin user '${SMOOTHLLM_INIT_USER}'..."
  smoothllm-admin \
    --state-db "${STATE_DB}" \
    --create-user "${SMOOTHLLM_INIT_USER}" \
    --password-env SMOOTHLLM_INIT_PASSWORD >/dev/null 2>&1 || true
fi

ADMIN_ARGS=(
  "--host" "127.0.0.1"
  "--port" "8420"
  "--state-db" "${STATE_DB}"
  "--tuples-dir" "/usr/share/smoothllm/tuples"
  "--ui-dir" "${UI_DIR}"
)
if [[ "${ALLOW_MUTATIONS}" == "1" ]]; then
  ADMIN_ARGS+=("--allow-mutations")
fi
if [[ -n "${SMOOTHLLM_AUTH_TOKEN:-}" ]]; then
  ADMIN_ARGS+=("--auth-token" "${SMOOTHLLM_AUTH_TOKEN}")
fi

PIDS=()
cleanup() {
  for pid in "${PIDS[@]}"; do
    kill -TERM "${pid}" 2>/dev/null || true
  done
  wait || true
}
trap cleanup TERM INT

echo "==> Starting smoothllm-admin on 127.0.0.1:8420..."
smoothllm-admin "${ADMIN_ARGS[@]}" &
PIDS+=("$!")

echo "==> Starting smoothllm-gateway on 127.0.0.1:8421..."
smoothllm-gateway --host 127.0.0.1 --port 8421 --state-db "${STATE_DB}" &
PIDS+=("$!")

if [[ "${DISABLE_NGINX}" != "1" ]]; then
  echo "==> Starting nginx HTTPS proxy on :80/:443..."
  nginx -g "daemon off;" &
  PIDS+=("$!")
fi

wait -n "${PIDS[@]}"
rc=$?
cleanup
exit "${rc}"
