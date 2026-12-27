# SmoothLLM

Local inference breaks on driver drift, not on missing compiler flags. SmoothLLM is a bare-metal Linux distribution based on Debian Trixie and [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel) that pins the kernel, firmware, and native compute runtime as a tested unit.

Its foundation is a qualified native compute environment: signed, upgradeable, and recoverable ROCm/TheRock, Vulkan, CPU, CUDA, and Intel stacks on which unmodified [Smoothinfer](https://github.com/RakuenSoftware/Smoothinfer), [smooth-radiance](https://github.com/RakuenSoftware/smooth-radiance), `llama.cpp`, and `vLLM` run through their normal interfaces. A kernel or system default ships only when controlled bare-metal comparisons beat run-to-run variance, and every default ships with rollback.

On top of that foundation, SmoothLLM ships a single-pane SmoothGUI control plane (`smoothllm-admin`, `smoothllm-hostctl`, `smoothllm-gateway`) managing `Smoothinfer`, `smooth-radiance`, and `llama.cpp`, with [Aimee](https://github.com/RakuenSoftware/aimee) and [Aimee Native](https://github.com/RakuenSoftware/aimee-native) integrated as first-class packages. Direct inference defaults to port `:8000`; `aimee-native` listens on `:8001` and asynchronously ingests completed conversations into Embedded Aimee (`:8743`). Where a target hardware tuple is still awaiting physical boot or soak testing, this repository marks it `experimental` or `software_verified` rather than `qualified`. See [Scope](docs/SCOPE.md) for boundaries, guardrails, and the evidence standard, and [Managed inference](docs/INFERENCE-PLATFORM.md), [GUI design](docs/GUI-DESIGN.md), [Heterogeneous AMD](docs/HETEROGENEOUS-AMD.md), and [ADRs](docs/adr/README.md) for architecture.

```mermaid
flowchart LR
    Client["Client / IDE / Wake Proxy"] --> GW["smoothllm-gateway (:8421) / Direct (:8000, :8001)"]
    GW --> AN["aimee-native (:8001, 3-slot banks + async ingest)"]
    GW -->|"AF_UNIX / Direct :8000"| Apps["Native Engines (Smoothinfer, smooth-radiance, llama.cpp)"]
    AN --> Apps
    AN -. "Local UDS aimee-http.sock (zero-HTTPS) recall + /v1/sessions/record_transcript + /v1/memory/store" .-> Aimee["Embedded Aimee (aimee-embedded / UDS / :8743 / /aimee-app)"]
    Aimee -. "SYNTHESIS_ENDPOINT (:8000 direct)" .-> Apps
    Apps --> Runtimes["Pinned Runtimes (ROCm/TheRock, Mesa 26.1.6, CUDA 13.5, XDNA/IVPU, GGML_BACKEND_DL)"]
    Runtimes --> OS["SmoothKernel 7.4 + TuneD + sysctl + iommu=pt + udev"]
    OS --> HW["Bare-Metal Hardware (AMD / NVIDIA / Intel / NPU)"]
    Admin["smoothllm-admin + smoothllm-hostctl + SmoothGUI + smoothllm-sleepd"] -. "lifecycle, placement, diagnostics, rollback, power" .-> OS
    Admin -. "unit-scoped config, health, schedules" .-> Apps
```

SmoothLLM shares six repositories with the Smooth* ecosystem: [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel) for kernels, [smoothiso](https://github.com/RakuenSoftware/smoothiso) for the installer, [smoothapt](https://github.com/RakuenSoftware/smoothapt) for the APT archive, [SmoothGUI](https://github.com/RakuenSoftware/smoothgui) for the administration UI, [Smoothinfer](https://github.com/RakuenSoftware/Smoothinfer) for heterogeneous inference, and [smooth-radiance](https://github.com/RakuenSoftware/smooth-radiance) for the bare-metal AMD Radiance engine ([Architecture](docs/ARCHITECTURE.md)).

## Current status (2026-12-27)

- **Single-binary `aimee-embedded`, zero-HTTPS local UDS, Smoothinfer, and `:8001` ingestion integrated:** SmoothLLM pins `aimee` `v1.3.1` (`a2013a488`, single native `/usr/bin/aimee-embedded` server + thin client over local `/var/lib/aimee/aimee-http.sock` with kernel `SO_PEERCRED`), `aimee-native` `v0.3.8-7a374e8` (`7a374e8`, 9 canonical models including `inkling-2-mini`, zero-config local UDS startup, zero-DNS IP fast-path, `TCP_NODELAY` + `SO_KEEPALIVE` bridge, `serve-smoothinfer` 3-slot banks on `:8001`), and `Smoothinfer` `v0.1.0-b4d18a7` (`b4d18a7`, unified HIP/CUDA/Vulkan/CPU kernels, `VkPipelineCache`, DFlash2 CUDA graph, HIP verify graph, 7 universal formats, `:8000` direct + `--unix-socket` IPC). `aimee-native` runs with `--ingest-conversations` enabled by default so completed `:8001` turns persist asynchronously into Embedded Aimee over local UDS (`POST /v1/sessions/record_transcript` and `POST /v1/memory/store`), while `SYNTHESIS_ENDPOINT` targets `:8000` directly to prevent extraction loops ([Performance](docs/PERFORMANCE.md)).
- **Linux `7.4` final promoted to SmoothKernel production:** `v7.4-b7e1cfb` (`7.4.0-96-smoothkernel`, OpenZFS `2.4.5-96`) is now the pinned kernel baseline across `iso/` and `tuples/*.json`, paired with `packaging/kernel/smoothllm-inference.fragment`, `packaging/sysctl/98-smoothllm-inference.conf`, `/dev/accel/*` NPU udev rules, and NVMe `queue/scheduler="none"` ([Linux 7.4 integration](docs/LINUX-7.4-INTEGRATION.md)).

- **Default ROCm runtime (TheRock):** `tuples/0.5-amd-therock.json` makes TheRock (`/opt/smoothllm/therock`) the default AMD ROCm runtime across RDNA3 (`gfx1100`) and Vega 20 (`gfx906`/MI50). Engine units scope `LD_LIBRARY_PATH` and `ROCM_PATH` per service without touching `/etc/ld.so.conf.d/` or setting `HSA_OVERRIDE_GFX_VERSION`.
- **Bare-metal `smooth-radiance` and Aimee Native live on `.252`:** [smooth-radiance](https://github.com/RakuenSoftware/smooth-radiance) (`2.11.0.31`) replaces upstream Radiance, ships via `smoothapt` (`public/smoothllm`), and runs live on `.252` with `aimee-native-radiance.service` (`--limit-tokens 2048`) validated end-to-end.
- **Configurable N-bank host RAM striping (`smoothllm.ram_banks`):** Both engine adapters (`RadianceAdapter`, `LlamaCppAdapter`) partition host RAM across a configurable number of 2 MiB-aligned banks (default **16**, range **1 to 64**) and emit unit-scoped `SMOOTHLLM_RAM_BANKS`, `SMOOTHLLM_RAM_WORKERS`, `OMP_PROC_BIND=spread`, and `OMP_PLACES=cores`. On `.252` (Threadripper 3970X, 8 L3 CCXs, 256 GiB quad-channel DDR4-3600, 2 GiB working set, 5 repeats), 16 banks + 8 CCX-spread threads + `1024 B` `_MM_HINT_NTA` read reached **86.06 GB/s** median (**+22.7%** over **70.13 GB/s** close-packed) and non-temporal copy reached **87.22 GB/s** ([CPU topology research](docs/CPU-TOPOLOGY-RESEARCH.md)).
- **Milestones 0.1 and 0.2 qualified:** `tuples/0.1-gfx1100.json` passes `18/18` qualification checks on bare-metal dual RX 7900 XTX (`7.2.15-93-smoothkernel`, ROCm `10.2.0-2`, Mesa `26.1.6-1~bpo13+1`). SmoothKernel delivers **+43.24%** HIP `tg128` (`67.22` vs. `46.93 t/s`) and **+1.95%** Vulkan/RADV `tg128` (`57.58` vs. `56.48 t/s`) over stock Debian 13 (`6.12.121`). Upstream `vLLM 0.35.0` (`tp=2`), S3 idle auto-sleep with Wake-on-Demand, last-known-good rollback, and the `smoothllm` APT suite in `smoothapt` are live and verified ([Benchmark results](docs/BENCHMARK-RESULTS-0.1.md)).
- **Milestones 0.3 and 0.4 measured:** `iommu=pt` raises Radiance `tp=2` throughput by **+6.8% to +9.4%** and P2P/H2D bandwidth by **+7.3%** (`14.22 GB/s`). `smoothllm-performance` keeps `5 COMPUTE` with `DPM=auto` and `force_latency=10` (preserving SCLK boost for **680.4 tok/s** aggregate at `c=8` on `qwen4-iq6r` `8x128k`). `ui-smoothgui` ships compiled `@rakuensoftware/smoothgui` (`0.13.0`) live on bare metal, and portable `GGML_BACKEND_DL` CPU dispatch delivers **+144.5%** AMD `pp64` and **+442.2%** Intel i7-14700K `pp512`.
- **Linux `7.4-rc6` qualification baseline:** Isolated `VARIANT=rc6-bore-thinlto` (Linux `7.4-rc6` + BORE + Clang 19 ThinLTO + `X86_NATIVE_CPU`) booted bare-metal and hit **686.7 tok/s** (`98.5 tok/s` per slot) at `c=8` and **194.1 tok/s** (`11.98 ms` ITL `p50`) at `c=1`, clearing Linux `7.4` final promotion ([Linux 7.4 integration](docs/LINUX-7.4-INTEGRATION.md)).
- **Experimental NVIDIA and Intel tuples:** RTX 5080 (CUDA `13.5.79` `sm_120`, driver `620.70.10`, **935.51 t/s** `tg128`) and Intel UHD 770 (Mesa `26.1.6` ANV Vulkan `1.4.354`, **37.77 t/s** `tg128`) passed ABI and 3-repeat cross-vendor determinism in a Debian 13 Proxmox LXC. Both stay `experimental` until bare-metal SmoothKernel boot passes.

## Components in this repository

- **Tuple manifests (`tuples/`):** `0.5-amd-therock.json` (default ROCm/TheRock multi-arch including MI50 `gfx906`), `0.1-gfx1100.json` (`qualified` legacy ROCm 10.2), `0.1-cpu-vulkan.json`, `0.3-rtx5080-cuda.json` (`experimental`), `0.4-intel-sycl-vulkan.json` (`experimental`), and `0.5-gfx1100-gfx906-experimental.json`.
- **APT and udev policy (`packaging/`):** deb822 sources, pinning rules blocking unversioned metapackages and `amdgpu-dkms` or Debian ROCm 5.x mixing, opt-in NVIDIA CUDA pins, least-privilege `/dev/kfd` + render node rules, and `ACTION=="add|move"` Wake-on-LAN rules.
- **Python 3.11+ stdlib CLIs and services (`src/smoothllm/`):** `smoothllm-diag`, `smoothllm-bench`, `smoothllm-admin`, `smoothllm-hostctl`, `smoothllm-gateway`, `smoothllm-ctl`, `smoothllm-power`, and `smoothllm-wake`, with zero third-party Python dependencies.
- **Web UI (`ui-smoothgui/` and `ui/`):** React/TypeScript admin UI built on `@rakuensoftware/smoothgui` (`0.13.0`), plus a zero-Node static fallback and nginx HTTPS proxy template (`packaging/nginx/smoothllm-admin.conf`).
- **TuneD and systemd (`packaging/tuned/`, `packaging/systemd/`):** `smoothllm-general`, `smoothllm-performance`, and `smoothllm-efficiency` profiles alongside `smoothllm-admin.service` and `smoothllm-sleepd.service`.
- **Installer and Debian packaging (`iso/`, `debian/`):** headless Debian Trixie `smoothiso` wrapper hooks and native packaging for `smoothllm-tools`, `smoothllm-tuned-profiles`, and `smoothllm-apt-config`.

Run the unit test suite or live host inspection locally:

```bash
make test
make diag-inspect
```

## Documentation

| Document | Scope |
|---|---|
| [Scope](docs/SCOPE.md) | Deliverables, non-goals, evidence standard, and safety guardrails |
| [Architecture](docs/ARCHITECTURE.md) | Ecosystem boundaries, admin service, and kernel tracking |
| [Roadmap](docs/ROADMAP.md) | OS milestones and managed inference/GUI roadmap, hardware order, and acceptance gates |
| [Managed inference](docs/INFERENCE-PLATFORM.md) | Three accepted engines, native packaging, management API, model deployment and scheduling, resource planning and multi-model operation |
| [GUI design](docs/GUI-DESIGN.md) | Ecosystem-wide SmoothGUI design convergence, existing-page modernization and single-pane web workflows |
| [Heterogeneous AMD](docs/HETEROGENEOUS-AMD.md) | MI50/GPU qualification, Radiance mixed-device execution, memory budgets and validation gates |
| [M0 audit](docs/M0-AUDIT.md) | Verified Milestone 0 baseline: backend/packaging, upstream engine pins, Aimee / `aimee-native`, and AMD ROCm/Radiance blockers |
| [M0 GUI audit](docs/M0-GUI-AUDIT.md) | Cross-product SmoothNAS/SmoothRouter/SmoothLLM audit, 17 reference screenshots, and per-page migration plan |
| [ADRs](docs/adr/README.md) | Foundational architectural decisions (ADR-0001 through ADR-0007) for managed inference, SmoothGUI, heterogeneous AMD, and Aimee |
| [Benchmark results](docs/BENCHMARK-RESULTS-0.1.md) | Bare-metal (dual RX 7900 XTX), PVE LXC (RTX 5080, Intel UHD 770, i7-14700K), and Linux `7.4-rc6` measurements |
| [Support matrix](docs/SUPPORT-MATRIX.md) | Generated hardware and runtime qualification table from `tuples/*.json` |
| [Operator guide](docs/OPERATOR-GUIDE.md) | Runbook for inspection, qualification gates, rollback, and A/B benchmarks |
| [Docker container](docs/DOCKER.md) | Multi-stage Debian Trixie container build, Compose overlays (AMD/NVIDIA/CPU), and host-kernel limits |
| [Power management](docs/POWER-MANAGEMENT.md) | Wake-on-LAN, idle auto-sleep (`smoothllm-sleepd`), and wake-on-demand proxy (`smoothllm-wake`) |
| [GPU compatibility](docs/GPU-COMPATIBILITY.md) | Native AMD, NVIDIA, and Intel compute stacks and pinning |
| [Channels](docs/CHANNELS.md) | APT suite layout, pinning, and `smoothapt` publication |
| [Performance](docs/PERFORMANCE.md) | Settled findings and remaining tuning hypotheses |
| [Benchmarks](docs/BENCHMARKS.md) | Controlled OS comparison methodology and variance gates |
| [Linux 7.4 integration](docs/LINUX-7.4-INTEGRATION.md) | RC snapshot tracking, 7.2-to-7.4 patch audit, and `VARIANT=` isolation |
| [Investigation](docs/INVESTIGATION.md) | Feasibility index across research workstreams |
| [Build and packaging research](docs/BUILD-PACKAGING-RESEARCH.md) | SmoothKernel build audit and compute dependency closure |
| [Kernel and userspace research](docs/KERNEL-USERSPACE-RESEARCH.md) | Kernel capabilities, compiler flags, and library dispatch |
| [System tuning research](docs/SYSTEM-TUNING-RESEARCH.md) | TuneD, systemd, and measurement controls |
| [Accelerator and I/O research](docs/ACCELERATOR-IO-RESEARCH.md) | PCIe peer DMA, IOMMU passthrough, and model loading |
| [UMA and release research](docs/UMA-RELEASE-RESEARCH.md) | Shared-memory accelerators and driver qualification |
| [Coherent memory research](docs/COHERENT-MEMORY-RESEARCH.md) | Intel USM, NVIDIA ATS/CDMM, and memory tiering |
| [CPU topology research](docs/CPU-TOPOLOGY-RESEARCH.md) | ISA dispatch, memory bandwidth, and hybrid P/E scheduling |
| [Serving latency research](docs/SERVING-LATENCY-RESEARCH.md) | Concurrency, TTFT/ITL tail latency, and NIC coalescing |
| [Kernel profile training](docs/KERNEL-PROFILE-TRAINING.md) | AutoFDO and Propeller training constraints |
| [Userspace ABI research](docs/USERSPACE-ABI-RESEARCH.md) | Runtime ISA dispatch, `glibc-hwcaps`, and ABI audits |

## License

SmoothLLM is licensed under the **Apache License, Version 2.0** ([LICENSE](LICENSE), [NOTICE](NOTICE)), except where another license applies to a specific component or distributed package:

| Component | License | Notes |
| --- | --- | --- |
| SmoothLLM control plane, adapters, packaging, ISO scripts, Docker definitions, UI sources, docs | `Apache-2.0` | [LICENSE](LICENSE), [NOTICE](NOTICE) |
| Linux kernel / SmoothKernel (`linux-image-smoothkernel`) | `GPL-2.0-only` | Kernel packages installed from SmoothAPT or assembled into ISO images |
| `@rakuensoftware/smoothgui` and compiled `smoothllm-ui` bundle | `AGPL-3.0-only` | Vendored UI library ([LICENSES/AGPL-3.0-only.txt](LICENSES/AGPL-3.0-only.txt)) |
| Aimee and Aimee Native (`smoothllm-aimee-*`) | `AGPL-3.0-only` | Isolated SmoothAPT packages |
| `Smoothinfer` (`smoothllm-backend-smoothinfer*`) | `Apache-2.0` | Primary heterogeneous inference engine (7 backend split packages) |
| `smooth-radiance` | `Apache-2.0` | Managed inference engine |
| `llama.cpp` | `MIT` | Managed inference engine |
| TheRock ROCm runtime | `MIT AND Apache-2.0 WITH LLVM-exception` | GPU runtime |
