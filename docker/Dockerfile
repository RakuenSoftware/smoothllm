# Multi-stage Docker build for SmoothLLM (Debian Trixie).
# Note: Containerized SmoothLLM cannot ship SmoothKernel, BORE, iommu=pt, TuneD,
# or S3 sleep/wake; host kernel and GPU drivers remain the host OS's responsibility.

FROM node:22-bookworm-slim AS ui-builder
WORKDIR /build/ui-smoothgui
COPY ui-smoothgui/package.json ui-smoothgui/package-lock.json ./
COPY ui-smoothgui/vendor ./vendor
RUN npm ci --no-audit --no-fund
COPY ui-smoothgui/ ./
RUN npm run typecheck && npm run build

FROM debian:trixie-slim AS runtime

ARG SMOOTHLLM_VERSION=0.2.0-docker
ARG INSTALL_SMOOTH_RADIANCE=1

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    SMOOTHLLM_CONTAINER=1 \
    SMOOTHLLM_RAM_BANKS=16 \
    OMP_PROC_BIND=spread \
    OMP_PLACES=cores

LABEL org.opencontainers.image.title="SmoothLLM" \
      org.opencontainers.image.description="SmoothLLM managed local inference appliance container (smooth-radiance + llama.cpp + SmoothGUI)" \
      org.opencontainers.image.source="https://github.com/RakuenSoftware/smoothllm" \
      org.opencontainers.image.version="${SMOOTHLLM_VERSION}"

# Base runtime, diagnostics, Vulkan userspace, nginx TLS proxy, and tini init
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      ethtool \
      gnupg \
      jq \
      libvulkan1 \
      lm-sensors \
      mesa-vulkan-drivers \
      nginx-light \
      numactl \
      openssl \
      pciutils \
      python3 \
      python3-pip \
      python3-setuptools \
      tini \
      vulkan-tools \
    && rm -rf /var/lib/apt/lists/*

# Configure smoothapt (public/smoothllm) and optionally install smooth-radiance
COPY packaging/apt/smoothllm-smoothkernel.sources /etc/apt/sources.list.d/smoothllm-smoothkernel.sources
COPY scripts/setup-smoothapt-keyring.sh /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh
RUN chmod 0755 /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh \
    && if [ "${INSTALL_SMOOTH_RADIANCE}" = "1" ]; then \
         /usr/share/smoothllm/scripts/setup-smoothapt-keyring.sh || true; \
         apt-get update && apt-get install -y --no-install-recommends smooth-radiance || true; \
         rm -rf /var/lib/apt/lists/*; \
       fi

# Install SmoothLLM Python package (zero third-party Python dependencies)
WORKDIR /opt/smoothllm-src
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip3 install --no-cache-dir --no-build-isolation --break-system-packages --no-deps . \
    && rm -rf /opt/smoothllm-src

# Install runtime data, tuples, benchmark suites, backend manifests, and UIs
COPY tuples/ /usr/share/smoothllm/tuples/
COPY bench/suites/ /usr/share/smoothllm/suites/
COPY packaging/backends/ /usr/share/smoothllm/backends/
COPY ui/ /usr/share/smoothllm/ui-fallback/
COPY --from=ui-builder /build/ui-smoothgui/dist/ /usr/share/smoothllm/ui/

# Container nginx config and entrypoint
COPY docker/nginx-container.conf /etc/nginx/nginx.conf
COPY docker/entrypoint.sh /usr/local/bin/smoothllm-entrypoint
RUN chmod 0755 /usr/local/bin/smoothllm-entrypoint \
    && mkdir -p /var/lib/smoothllm/models /var/lib/smoothllm/artifacts /var/lib/smoothllm/snapshots \
                /etc/smoothllm/tls /etc/smoothllm/deployments /run/smoothllm \
    && rm -f /etc/nginx/sites-enabled/default

VOLUME ["/var/lib/smoothllm", "/etc/smoothllm"]

EXPOSE 80 443 8421

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8420/api/v1/health >/dev/null || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/smoothllm-entrypoint"]
