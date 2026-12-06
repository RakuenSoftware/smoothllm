# Roadmap

Design-stage milestones, not delivery commitments. Proposed hardware order, ranked by what is physically available for qualification. A vendor moves earlier only when matching hardware and a CI runner exist.

## Hardware order

1. **Reference workstation:** Threadripper 3970X, 256 GB DDR4, 2× RX 7900 XTX (gfx1100), an RTX 5080 (GB203, Blackwell), Optane. It covers AMD HIP, RADV/Vulkan, CPU, multi-GPU peer transfers and NUMA, and also NVIDIA CUDA on Blackwell, which requires the open kernel modules ([UMA-RELEASE-RESEARCH](UMA-RELEASE-RESEARCH.md)). Its Zen 2 CPU has no documented branch-sampling path for AutoFDO/Propeller ([KERNEL-PROFILE-TRAINING](KERNEL-PROFILE-TRAINING.md)), so it is a validation target only for kernel PGO.
2. **Next AMD:** Ryzen AI Max (gfx1151, UMA) and a Zen 4 machine for profile collection.
3. **NVIDIA:** the reference workstation's RTX 5080 first (open modules, signed DKMS), then RTX 3090/4090 for the proprietary/legacy branch paths.
4. **Intel:** Arc A770/B580 and Core Ultra iGPU, then the NPU.

### The reference workstation is a production hypervisor

As of 2026-12-06 the 3970X host runs Proxmox VE 9.2 (kernel 7.0.14-pve) with always-on production containers, including the aimee server, CI runners and a GPU-backed llama.cpp service. Sustained high load is normal. That rules out three things:

- **Kernel A/B boots** (stock Debian, SmoothKernel, variants) require rebooting the hypervisor. They need planned maintenance windows, or better, a dedicated boot disk so SmoothLLM runs bare-metal without replacing PVE.
- **Benchmarks** must not run while containers are active. The evidence standard needs an idle host: stop or migrate the workloads, and record that in the manifest.
- **GPU passthrough** to containers (llama-qwen4 and others) must be released before the host or a SmoothLLM boot uses `/dev/kfd`.

Non-disruptive work (apt simulation, package and index research, kernel builds elsewhere) can continue without a window.

## Milestones

| Milestone | Scope | Exit criteria |
|---|---|---|
| 0.1 | Headless Debian/SmoothKernel image via a smoothiso wrapper. RADV/Vulkan (trixie-backports Mesa 26.1 plus firmware) and CPU qualified for gfx1100; AMD ROCm 7.2.4 (Noble packages, apt-resolves on Trixie) qualified at runtime or replaced by a Trixie rebuild. Pinned, qualified kernel. Diagnostics CLI | Unmodified upstream llama.cpp (Vulkan, CPU) installs and runs on the reference workstation; HIP once the ROCm decision lands. Recovery and rollback work. Stock Debian 13 vs SmoothLLM baseline published |
| 0.2 | Reproducible OS benchmark suite, driver/runtime manifests, own APT suite. Admin service API | Controlled Debian/Ubuntu/CachyOS comparisons with raw data. vLLM (ROCm) qualified |
| 0.3 | Shared kernel experiments (SmoothKernel variants) and TuneD profiles. NVIDIA CUDA if hardware is available | Isolated BORE, HZ/preemption, compiler, memory, NUMA and power results. Defaults only where measured, with rollback |
| 0.4 | Optimized userspace variants (glibc-hwcaps), admin UI on SmoothGUI. Intel SYCL/Level Zero if hardware is available | ABI, correctness, security-update cadence and measured benefit for each variant |
| 0.5 | Broader hardware and application qualification. Optional OpenVINO/NPU. Kernel PGO if a profiling host exists | Native upstream application compatibility and sustained-load tests |
| 1.0 | Qualified distribution | Published support matrix, reproducible signed releases, regression gates and recovery |

## Immediate work

1. **SmoothKernel experimental variants.** Merged in [SmoothKernel #35](https://github.com/RakuenSoftware/smoothkernel/pull/35): isolated variant releases, versions, build and output directories; no `linux-libc-dev` or metapackages; BORE/HZ/preemption/compiler/LTO/fragment knobs with resolved-config assertions; pinned RC sources; build manifests. A full variant build (`VARIANT=bore-off KERNEL_BORE=0`, 7.2.15-89) succeeded on 2026-12-06, with packaged config, manifest and Debian version ordering verified. Next: boot it, which needs a maintenance window or dedicated disk on the reference host.
2. **Baseline measurement on the reference workstation.** Stock Debian 13 kernel against production SmoothKernel, using a fixed llama.cpp build (HIP and Vulkan) and fixed model, following [BENCHMARKS](BENCHMARKS.md). This decides whether a performance story exists beyond the compute environment.
3. **ROCm for gfx1100 on Trixie.** The index-level closure is done: Debian's ROCm resolves completely, rocBLAS ships gfx1100 kernels, backports has a HIP ggml backend, and AMD publishes no Debian 13 dist ([results](BUILD-PACKAGING-RESEARCH.md#index-level-rocm-closure-for-gfx1100-2026-12-06)). An apt solver simulation and a physical smoke test followed ([results](BUILD-PACKAGING-RESEARCH.md#physical-smoke-test-on-the-reference-workstation-2026-12-06)). Debian's ROCm computes correctly but is too old for current llama.cpp HIP (needs ROCm ≥ 6.3); Vulkan works today. AMD's ROCm 7.2.4 Noble packages resolve cleanly on Trixie ([plan](GPU-COMPATIBILITY.md#tracking-current-mesa-firmware-and-rocm)). Next: a runtime test of 7.2.4 (rocminfo, rocBLAS, llama.cpp HIP) on the 7900 XTX, then Mesa 26.1 from backports for the Vulkan comparison.
4. **Kernel tracking decision.** Choose between pinning and a qualified channel ([ARCHITECTURE](ARCHITECTURE.md#kernel-tracking)).
5. **Identify Radiance upstream** or drop it from the target list ([SCOPE](SCOPE.md#application-targets)).

## Open decisions

Exact driver versions, hardware CI runners, package variants, the admin service's relation to `tierd`, kernel tracking, signing readiness, redistribution and benchmark thresholds.
