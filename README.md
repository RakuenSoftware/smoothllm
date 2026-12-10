# SmoothLLM

SmoothLLM is a bare-metal Linux distribution for local LLM inference. It is based on Debian Trixie and [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel). Think of CachyOS's performance-oriented approach, applied to inference and held to measured evidence.

Its first deliverable is a **qualified native compute environment**: coherent, signed and recoverable ROCm/HIP, Vulkan and CPU stacks (CUDA and SYCL/Level Zero later) on which unmodified llama.cpp and vLLM install and run through their normal interfaces. Performance tuning comes second. Kernel, userspace and system defaults ship only where controlled OS comparisons against Debian, Ubuntu and CachyOS show a benefit beyond run-to-run variance. See [Scope](docs/SCOPE.md) for what SmoothLLM delivers, what it deliberately does not, and the evidence rules every document follows.

SmoothLLM shares the Smooth* infrastructure: SmoothKernel (kernel), [smoothiso](https://github.com/RakuenSoftware/smoothiso) (installer), [smoothapt](https://github.com/RakuenSoftware/smoothapt) (APT archive) and the [SmoothGUI](https://github.com/RakuenSoftware/smoothgui) component library for its administration UI ([Architecture](docs/ARCHITECTURE.md)).

## Documentation

| Document | Scope |
|---|---|
| [Scope](docs/SCOPE.md) | Deliverables, non-goals, application targets, evidence standard, guardrails |
| [Architecture](docs/ARCHITECTURE.md) | Distribution boundaries, shared infrastructure and system administration |
| [Roadmap](docs/ROADMAP.md) | Milestones, hardware ordering and immediate work |
| [GPU compatibility](docs/GPU-COMPATIBILITY.md) | Native accelerator stacks and qualification |
| [Support matrix](docs/SUPPORT-MATRIX.md) | Generated hardware/runtime qualification matrix from `tuples/*.json` |
| [Benchmark & qualification results](docs/BENCHMARK-RESULTS-0.1.md) | Measured bare-metal (dual RX 7900 XTX) and PVE LXC (RTX 5080, Intel UHD 770, i7-14700K) qualification results |
| [Power management](docs/POWER-MANAGEMENT.md) | Wake-on-LAN, idle auto-sleep (`smoothllm-sleepd`), and wake-on-demand proxy |
| [Operator guide](docs/OPERATOR-GUIDE.md) | Runbook for inspection, qualification gates, rollback, and A/B benchmarks |
| [Performance](docs/PERFORMANCE.md) | Kernel, userspace and system tuning hypotheses |
| [Benchmarks](docs/BENCHMARKS.md) | Controlled OS comparisons and release gates |
| [Investigation](docs/INVESTIGATION.md) | Feasibility findings and research workstreams |
| [Kernel and userspace research](docs/KERNEL-USERSPACE-RESEARCH.md) | Verified kernel capabilities, compiler and memory experiments, Debian library variants |
| [Build and packaging research](docs/BUILD-PACKAGING-RESEARCH.md) | SmoothKernel build audit and native compute dependency qualification |
| [System tuning research](docs/SYSTEM-TUNING-RESEARCH.md) | TuneD, systemd, topology and measurement experiments |
| [Accelerator and I/O research](docs/ACCELERATOR-IO-RESEARCH.md) | GPU memory, PCIe peer DMA and model loading |
| [UMA and release research](docs/UMA-RELEASE-RESEARCH.md) | Shared-memory accelerators and kernel/driver qualification |
| [Coherent memory research](docs/COHERENT-MEMORY-RESEARCH.md) | Intel USM, NVIDIA ATS/CDMM and memory tiering |
| [CPU topology research](docs/CPU-TOPOLOGY-RESEARCH.md) | ISA, bandwidth, resctrl and CPU power qualification |
| [Serving latency research](docs/SERVING-LATENCY-RESEARCH.md) | Network queues, interrupts and kernel housekeeping |
| [Linux 7.4 integration](docs/LINUX-7.4-INTEGRATION.md) | RC source handling, patch audit, qualification and snapshot refresh |
| [Kernel profile training](docs/KERNEL-PROFILE-TRAINING.md) | AutoFDO, Propeller, training and holdout validation |
| [Userspace ABI research](docs/USERSPACE-ABI-RESEARCH.md) | Library dispatch, dependency reachability and ABI qualification |

## Implementation

Headless Debian Trixie + SmoothKernel distribution components in this repository:

- `tuples/` — hardware/runtime tuple manifests: `0.1-gfx1100.json` (**`qualified`** — AMD RX 7900 XTX ROCm 10.2 + Mesa 26.1.6), `0.1-cpu-vulkan.json` (CPU/Vulkan fallback), `0.3-rtx5080-cuda.json` (`experimental` — NVIDIA RTX 5080 open modules + CUDA 13.5, LXC-verified), and `0.4-intel-sycl-vulkan.json` (`experimental` — Intel Arc / UHD iGPU Xe/ANV, LXC-verified).
- `packaging/apt/` and `packaging/udev/` — deb822 APT sources, pinning rules (blocking unpinned metapackages, external `amdgpu-dkms`, and Debian ROCm 5.x mixing), optional NVIDIA CUDA pins, and least-privilege `/dev/kfd` + render node udev rules.
- `src/smoothllm/` — stdlib-only Python CLIs and local admin service:
  - `smoothllm-diag` (`inspect`, `topology`, `abi [--pid]`, `recommend [--packages]`, `gate`, `matrix`, `apt status`, `tuple verify|render-pins`, `rollback status|record|plan`, `profile list|select`, `manifest`, `runtime-manifest`)
  - `smoothllm-bench` (`run` with idle check & greedy correctness gate, `suite` for multi-case runs via `bench/suites/0.1-baseline.json`, `serve` / `compare-serve` for streaming TTFT & p50/p95/p99 inter-token latency, `load-time` for sequential/mmap model loading & page-fault accounting, `compare` / `compare-suite` / `compare-os` with run-to-run variance gating, `report` for Markdown publication, `monitor` for sustained thermal/power sampling)
  - `smoothllm-admin` (local-only HTTP API for diagnostics, topology, APT health, power/WoL, tuples/recommend/gate, rollback status/plan, profiles, and benchmark results; OpenAPI 3.1 spec in `docs/ADMIN-API.openapi.json`, static local UI in `ui/`, React/TypeScript SmoothGUI scaffold in `ui-smoothgui/`, nginx proxy template in `packaging/nginx/smoothllm-admin.conf`)
  - `smoothllm-power` (`status`, `enable-wol`, `check-idle`, `sleep-daemon`) and `smoothllm-wake` (`send` MagicPacket + wait, `proxy` transparent TCP wake-on-demand forwarder)
- `packaging/tuned/profiles/` and `packaging/systemd/` — experimental TuneD profiles (`smoothllm-general`, `smoothllm-performance`, `smoothllm-efficiency`) and hardened `smoothllm-admin.service`.
- `iso/` — headless Debian Trixie installer ISO builder and `smoothiso` hooks (`product.env`, `preseed.cfg`, `post-install.sh`, `build-iso.sh`, `packages.sh`, `embed.sh`, `configure.sh`).
- `debian/` — native Debian Trixie source packaging building `smoothllm-tools`, `smoothllm-tuned-profiles`, and `smoothllm-apt-config`.
- `scripts/` and `.github/workflows/` — non-destructive APT closure verification (`verify-apt-closure.sh`), physical compute smoke-test gate (`smoke-test-compute.sh`), CI `.deb` build/smoke-test (`ci.yml`), and attested `.deb` + hybrid BIOS/UEFI `.iso` release workflow (`release.yml`).

Run the test suite or live diagnostics locally:

```bash
make test
make diag-inspect
```

## Status

As of **2026-12-10** (see [Benchmark & qualification results](docs/BENCHMARK-RESULTS-0.1.md) and [Roadmap](docs/ROADMAP.md)):

- **Milestone 0.1 & 0.2 (`qualified`):** `tuples/0.1-gfx1100.json` is **`qualified`** (`18/18` gate pass) on bare-metal dual RX 7900 XTX (`7.2.15-93-smoothkernel`, ROCm `10.2.0-2`, Mesa `26.1.6-1~bpo13+1`). Controlled A/B vs. stock Debian 13 (`6.12.121`) measured **+43.24%** HIP `tg128` (`67.22` vs. `46.93 t/s`) and **+1.95%** Vulkan/RADV `tg128` (`57.58` vs. `56.48 t/s`); `DPM=high` via `smoothllm-performance` adds another **+10.57%** (`74.33 t/s`). Unmodified upstream `vLLM 0.35.0` (ROCm, `tp=2`), S3 idle auto-sleep + Wake-on-Demand, LKG rollback, and the `smoothllm` APT suite in `smoothapt` are live and verified.
- **Milestone 0.3 & 0.4 (AMD/Kernel/UI/CPU complete; NVIDIA & Intel LXC-verified):** BORE isolation (`+1.95%` Vulkan `tg128`, neutral on HIP), SmoothGUI (`@rakuensoftware/smoothgui` `0.13.0`), `glibc-hwcaps/x86-64-v3`, and portable `GGML_BACKEND_DL` (`+144.5%` AMD `pp64`, `+442.2%` Intel i7-14700K `pp512`) are verified. NVIDIA RTX 5080 (CUDA `13.5.79` `sm_120`, driver `620.70.10`, `935.51 t/s tg128`) and Intel UHD 770 (Mesa `26.1.6` ANV Vulkan `1.4.354`, `37.77 t/s tg128`) passed ABI and 3-repeat cross-vendor determinism in a Debian 13 PVE LXC and remain `experimental` until bare-metal SmoothKernel boot.

## License

See [LICENSE](LICENSE). Third-party components retain their respective licenses.
