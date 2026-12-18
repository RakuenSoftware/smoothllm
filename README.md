# SmoothLLM

Local inference breaks on driver drift, not on missing compiler flags. SmoothLLM is a bare-metal Linux distribution based on Debian Trixie and [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel) that pins the kernel, firmware, and native compute runtime as a tested unit.

Its first deliverable is a qualified native compute environment: signed, upgradeable, and recoverable ROCm/HIP, Vulkan, CPU, CUDA, and Intel stacks on which unmodified `llama.cpp`, `vLLM`, and [smooth-radiance](https://github.com/RakuenSoftware/smooth-radiance) run through their normal interfaces. Performance tuning remains measurement-gated. The accepted product roadmap adds native managed inference via llama.cpp (general purpose), [smooth-radiance](https://github.com/RakuenSoftware/smooth-radiance) (Rakuen's AMD-specific Radiance fork with fused RDNA3 kernels, native `/v1/native/banks`, and `--load-workers`) and Strata (specialized acceleration), with all model deployment, scheduling, multi-model resource allocation, lifecycle and inference/system management in a single SmoothGUI web interface. SmoothNAS and SmoothRouter are the ecosystem design references; existing SmoothLLM pages will be refined to share their look and feel. The appliance roadmap also integrates [Aimee](https://github.com/RakuenSoftware/aimee) and `aimee-native` as first-class citizens, with a single default-on checkbox enabling native memory and CLI tool banks for supported models at install time. See [Managed inference](docs/INFERENCE-PLATFORM.md), [GUI design](docs/GUI-DESIGN.md), [Heterogeneous AMD](docs/HETEROGENEOUS-AMD.md), [M0 audit](docs/M0-AUDIT.md), [M0 GUI audit](docs/M0-GUI-AUDIT.md), and [ADRs](docs/adr/README.md). These are planned capabilities, not current qualification claims. A kernel or system default ships only when controlled bare-metal comparisons beat run-to-run variance, and it ships with rollback. See [Scope](docs/SCOPE.md) for boundaries, guardrails, and the evidence standard.

```mermaid
flowchart LR
    Client["Client / IDE / Wake Proxy"] --> Apps["Unmodified Engines (llama.cpp, vLLM, Radiance)"]
    Apps --> Runtimes["Pinned Compute Runtimes (ROCm/TheRock, Mesa 26.1.6, CUDA 13.5, GGML_BACKEND_DL)"]
    Runtimes --> OS["SmoothKernel + TuneD + iommu=pt + udev"]
    OS --> HW["Bare-Metal Hardware (AMD / NVIDIA / Intel)"]
    Admin["smoothllm-admin + SmoothGUI + smoothllm-sleepd"] -. "diagnostics, rollback, power" .-> OS
    Admin -. "planned: managed model deployment and scheduling" .-> Apps
```

SmoothLLM shares four repositories with the Smooth* ecosystem: [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel) for kernels, [smoothiso](https://github.com/RakuenSoftware/smoothiso) for the installer, [smoothapt](https://github.com/RakuenSoftware/smoothapt) for the APT archive, and [SmoothGUI](https://github.com/RakuenSoftware/smoothgui) for the administration UI ([Architecture](docs/ARCHITECTURE.md)).

## Current status (2026-12-10)

- **Milestones 0.1 and 0.2 qualified:** `tuples/0.1-gfx1100.json` passes `18/18` qualification checks on bare-metal dual RX 7900 XTX (`7.2.15-93-smoothkernel`, ROCm `10.2.0-2`, Mesa `26.1.6-1~bpo13+1`). SmoothKernel delivers **+43.24%** HIP `tg128` (`67.22` vs. `46.93 t/s`) and **+1.95%** Vulkan/RADV `tg128` (`57.58` vs. `56.48 t/s`) over stock Debian 13 (`6.12.121`). Upstream `vLLM 0.35.0` (`tp=2`), S3 idle auto-sleep with Wake-on-Demand, last-known-good rollback, and the `smoothllm` APT suite in `smoothapt` are live and verified ([Benchmark results](docs/BENCHMARK-RESULTS-0.1.md)).
- **Milestones 0.3 and 0.4 measured:** `iommu=pt` raises Radiance `tp=2` throughput by **+6.8% to +9.4%** and P2P/H2D bandwidth by **+7.3%** (`14.22 GB/s`). `smoothllm-performance` keeps `5 COMPUTE` with `DPM=auto` and `force_latency=10` (preserving SCLK boost for **680.4 tok/s** aggregate at `c=8` on `qwen4-iq6r` `8x128k`). `ui-smoothgui` ships compiled `@rakuensoftware/smoothgui` (`0.13.0`) live on bare metal, and portable `GGML_BACKEND_DL` CPU dispatch delivers **+144.5%** AMD `pp64` and **+442.2%** Intel i7-14700K `pp512`.
- **Experimental Linux `7.4-rc6` verified:** Isolated `VARIANT=rc6-bore-thinlto` (Linux `7.4-rc6` + BORE + Clang 19 ThinLTO + `X86_NATIVE_CPU`) booted bare-metal and hit **686.7 tok/s** (`98.5 tok/s` per slot) at `c=8` and **194.1 tok/s** (`11.98 ms` ITL `p50`) at `c=1`. Production SmoothKernel stays on `7.2.15` until Linux `7.4` final ships ([Linux 7.4 integration](docs/LINUX-7.4-INTEGRATION.md)).
- **Experimental NVIDIA and Intel tuples:** RTX 5080 (CUDA `13.5.79` `sm_120`, driver `620.70.10`, **935.51 t/s** `tg128`) and Intel UHD 770 (Mesa `26.1.6` ANV Vulkan `1.4.354`, **37.77 t/s** `tg128`) passed ABI and 3-repeat cross-vendor determinism in a Debian 13 Proxmox LXC. Both stay `experimental` until bare-metal SmoothKernel boot passes.

## Components in this repository

- **Tuple manifests (`tuples/`):** `0.5-amd-therock.json` (default ROCm/TheRock multi-arch including MI50 `gfx906`), `0.1-gfx1100.json` (`qualified` legacy ROCm 10.2), `0.1-cpu-vulkan.json`, `0.3-rtx5080-cuda.json` (`experimental`), `0.4-intel-sycl-vulkan.json` (`experimental`), and `0.5-gfx1100-gfx906-experimental.json`.
- **APT and udev policy (`packaging/`):** deb822 sources, pinning rules blocking unversioned metapackages and `amdgpu-dkms` or Debian ROCm 5.x mixing, opt-in NVIDIA CUDA pins, least-privilege `/dev/kfd` + render node rules, and `ACTION=="add|move"` Wake-on-LAN rules.
- **Python 3.11+ stdlib CLIs and admin service (`src/smoothllm/`):** `smoothllm-diag`, `smoothllm-bench`, `smoothllm-admin`, `smoothllm-power`, and `smoothllm-wake`, with zero third-party Python dependencies.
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

See [LICENSE](LICENSE). Third-party components retain their respective licenses.
