# SmoothLLM Docker container

SmoothLLM ships a Debian Trixie container image (`ghcr.io/rakuensoftware/smoothllm`) alongside its bare-metal installer ISO. Use it when you want SmoothLLM's management plane (`smoothllm-admin`, `smoothllm-gateway`, SmoothGUI, `smoothllm-diag`, `smoothllm-bench`, `smooth-radiance`, and 16-bank host RAM striping defaults) on an existing Linux host without reinstalling the OS.

## What the container does not include

A container shares the host kernel. It cannot install or control SmoothKernel (`7.2.15`), the BORE scheduler (`sched_bore=1`), `iommu=pt`, TuneD profiles (`smoothllm-performance`), AMD DPM sysfs policies, or S3 idle auto-sleep (`smoothllm-sleepd`). Those measured OS gains require the bare-metal ISO ([BENCHMARK-RESULTS-0.1.md](BENCHMARK-RESULTS-0.1.md)).

On the host, you remain responsible for the kernel, GPU kernel drivers (`amdgpu`/`amdkfd` or `nvidia-kernel-open-dkms`), and device node permissions.

```mermaid
flowchart LR
    Client["Browser / OpenAI Client"] --> NG["nginx HTTPS (:443 -> :8443 host)"]
    subgraph Container["SmoothLLM Container (Debian Trixie + tini)"]
        NG --> AD["smoothllm-admin (:8420) + SmoothGUI"]
        NG -->|"/v1/ unbuffered"| GW["smoothllm-gateway (:8421)"]
        GW --> Eng["smooth-radiance / llama.cpp (SMOOTHLLM_RAM_BANKS=16)"]
    end
    Eng -->|"Passthrough (/dev/kfd + /dev/dri or NVIDIA)"| Host["Host Kernel & GPU Drivers"]
```

## Quick start

### AMD GPU host (ROCm/HIP and Vulkan)

```bash
docker compose -f docker/compose.yaml -f docker/compose.amd.yaml up -d
```

### NVIDIA GPU host (requires `nvidia-container-toolkit`)

```bash
docker compose -f docker/compose.yaml -f docker/compose.nvidia.yaml up -d
```

### CPU or Vulkan-only host

```bash
docker compose -f docker/compose.yaml up -d
```

Open `https://<host>:8443/` for SmoothGUI, or send OpenAI-compatible requests to `https://<host>:8443/v1/`.

## Build locally

```bash
docker build -f docker/Dockerfile -t smoothllm:local .
```

Pass `--build-arg INSTALL_SMOOTH_RADIANCE=0` to skip pulling `smooth-radiance` from `smoothapt` during offline builds.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `SMOOTHLLM_HTTPS_PORT` | `8443` | Host port mapped to container `:443` |
| `SMOOTHLLM_HTTP_PORT` | `8080` | Host port mapped to container `:80` (redirects to HTTPS) |
| `SMOOTHLLM_ALLOW_MUTATIONS` | `1` | Set `0` to run `smoothllm-admin` read-only |
| `SMOOTHLLM_RAM_BANKS` | `16` | Logical 2 MiB-aligned host RAM banks (`1..64`) |
| `SMOOTHLLM_INIT_USER` | unset | Optional initial SmoothGUI admin username provisioned on boot |
| `SMOOTHLLM_INIT_PASSWORD` | unset | Password for `SMOOTHLLM_INIT_USER` (never logged) |
| `SMOOTHLLM_DISABLE_NGINX` | `0` | Set `1` to skip container nginx when terminating TLS externally |
