# Auto-wire local operator shells in group aimee to the co-located aimee-embedded
# Unix domain socket (zero HTTPS/mTLS on the same host) when no remote authority
# is explicitly configured.
if [ -z "${AIMEE_EMBEDDED_SOCKET:-}" ]; then
    export AIMEE_EMBEDDED_SOCKET=/var/lib/aimee/aimee-http.sock
fi
if [ -z "${AIMEE_API_ENDPOINT:-}" ] && [ -z "${AIMEE_SERVER_URL:-}" ] && \
   [ ! -f "${HOME:-/nonexistent}/.config/aimee/remote.conf" ] && \
   [ -S "${AIMEE_EMBEDDED_SOCKET}" ] && [ -w "${AIMEE_EMBEDDED_SOCKET}" ]; then
    export AIMEE_API_ENDPOINT="unix:${AIMEE_EMBEDDED_SOCKET}"
fi
if [ -z "${SMOOTHINFER_BACKENDS_DIR:-}" ] && [ -d /usr/lib/smoothllm/smoothinfer/backends ]; then
    export SMOOTHINFER_BACKENDS_DIR=/usr/lib/smoothllm/smoothinfer/backends
fi
