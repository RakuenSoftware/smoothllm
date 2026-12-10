# Roadmap

Design-stage milestones, not delivery commitments. Proposed hardware order, ranked by what is physically available for qualification. A vendor moves earlier only when matching hardware and a CI runner exist.

## Hardware order

1. **Reference workstation:** Threadripper 3970X, 256 GB DDR4, 2× RX 7900 XTX (gfx1100), an RTX 5080 (GB203, Blackwell), Optane. It covers AMD HIP, RADV/Vulkan, CPU, multi-GPU peer transfers and NUMA, and also NVIDIA CUDA on Blackwell, which requires the open kernel modules ([UMA-RELEASE-RESEARCH](UMA-RELEASE-RESEARCH.md)). Its Zen 2 CPU has no documented branch-sampling path for AutoFDO/Propeller ([KERNEL-PROFILE-TRAINING](KERNEL-PROFILE-TRAINING.md)), so it is a validation target only for kernel PGO.
2. **Next AMD:** Ryzen AI Max (gfx1151, UMA) and a Zen 4 machine for profile collection.
3. **NVIDIA:** the reference workstation's RTX 5080 first. CUDA 13.5 on open module 615 is verified in a container ([results](BUILD-PACKAGING-RESEARCH.md#nvidia-cuda-135-on-the-rtx-5080-2026-12-06)); next is `nvidia-open` DKMS signed against SmoothKernel. Then RTX 3090/4090 for the proprietary/legacy branch paths.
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
| 0.1 | Headless Debian/SmoothKernel image via a smoothiso wrapper. Full Wake-on-LAN, idle auto-sleep (`smoothllm-sleepd`), and wake-on-demand proxy (`smoothllm-wake`) ([POWER-MANAGEMENT](POWER-MANAGEMENT.md)). AMD ROCm 10.x (native Debian 13 packages, pinned minor release), RADV/Vulkan (trixie-backports Mesa 26.1 plus firmware) and CPU qualified for gfx1100. Pinned, qualified kernel. Diagnostics CLI | **Qualified 2026-12-10** ([results](BENCHMARK-RESULTS-0.1.md)): unmodified upstream llama.cpp (HIP, Vulkan, CPU) verified on dual RX 7900 XTX, S3 idle sleep + wake-on-demand verified, LKG rollback verified, Stock Debian 13 vs. SmoothKernel baseline published (+43.2% HIP `tg128`) |
| 0.2 | Reproducible OS benchmark suite, driver/runtime manifests, own APT suite. Admin service API | **Qualified 2026-12-10** ([results](BENCHMARK-RESULTS-0.1.md)): Debian 13 vs. SmoothKernel baseline published; upstream vLLM `0.35.0` (ROCm, `tp=2`) qualified; `smoothllm` public APT suite added to `smoothapt` (`PR #12`) |
| 0.3 | Shared kernel experiments (SmoothKernel variants) and TuneD profiles. NVIDIA CUDA (RTX 5080, open modules, signed DKMS on SmoothKernel) | **AMD/Kernel/TuneD complete; RTX 5080 LXC-verified (2026-12-10)** ([results](BENCHMARK-RESULTS-0.1.md)): BORE isolated (`+1.95%` Vulkan `tg128`, neutral on HIP); BTF/`sched_ext` kept disabled; TuneD A/B verified (`+1.21%` + `DPM=high` `+10.57%` `tg128`, S3 resume re-apply); RTX 5080 CUDA `13.5.79` (`sm_120`, driver `620.70.10`) verified in PVE LXC (`935.51 t/s tg128`, 3/3 determinism, live APT pin enforcement). Bare-metal SmoothKernel boot + signed Secure Boot DKMS remain before promotion |
| 0.4 | Optimized userspace variants (glibc-hwcaps), admin UI on SmoothGUI. Intel SYCL/Level Zero if hardware is available | **SmoothGUI & CPU dispatch complete; Intel iGPU LXC-verified (2026-12-10)** ([results](BENCHMARK-RESULTS-0.1.md)): `ui-smoothgui` consumes `@rakuensoftware/smoothgui` (`0.13.0`); `glibc-hwcaps/x86-64-v3` and portable `GGML_BACKEND_DL` verified (`+144.5%` AMD `pp64`, `+442.2%` Intel i7-14700K `pp512`); Intel UHD 770 (Mesa `26.1.6` ANV Vulkan `1.4.354`) verified in PVE LXC (`788.93 t/s pp512`, `37.77 t/s tg128`, 3/3 cross-vendor determinism). Bare-metal SmoothKernel boot and SYCL/Level Zero remain before promotion |
| 0.5 | Broader hardware and application qualification. Optional OpenVINO/NPU. Kernel PGO if a profiling host exists | Native upstream application compatibility and sustained-load tests |
| 1.0 | Qualified distribution | Published support matrix, reproducible signed releases, regression gates and recovery |

## Immediate work

1. **Multi-OS baseline comparison (`compare-os`).** Run controlled bare-metal comparisons against Ubuntu 24.04 LTS and CachyOS on the dedicated dual-RX 7900 XTX host (matching the Debian 13 vs. SmoothKernel methodology in [BENCHMARKS.md](BENCHMARKS.md)).
2. **Kernel tracking & release signing.** Finalize pinning vs. qualified channel policy ([ARCHITECTURE](ARCHITECTURE.md#kernel-tracking)) and wire `smooth-secureboot` signing secrets for Secure Boot DKMS (`nvidia-kernel-open-dkms`).
3. **Additional bare-metal hardware qualification.** Bare-metal SmoothKernel boot + DKMS on NVIDIA RTX 5080 (`0.3-rtx5080-cuda`) and Intel Arc / Core Ultra (including SYCL/Level Zero, `0.4-intel-sycl-vulkan`), plus Zen 4/5 or Intel hybrid AutoFDO/Propeller kernel PGO when profiling hardware is available.

## Deferred

Known and accepted, not current priorities (2026-12-10):

- **Secure Boot signing.** Release signing secrets and `smooth-secureboot` are not yet wired into CI ([findings](BUILD-PACKAGING-RESEARCH.md#smoothkernel-boot-validation-in-a-vm-2026-12-06)).
- **BTF and `sched_ext`.** Evaluated in Milestone 0.3 and kept disabled in production SmoothKernel; BORE (`sched_bore=1`) already delivers the measured `+1.95%` Vulkan scheduling uplift without BTF/BPF LSM overhead ([results](BENCHMARK-RESULTS-0.1.md#6-milestone-03-bore-scheduler-isolation--btf--sched_ext-decision)).
- **Bare-metal RTX 5080 & Intel GPU boot.** Both stacks passed Debian 13 PVE LXC qualification, but bare-metal SmoothKernel boot requires a non-hypervisor host or maintenance window.

## Open decisions

Exact driver versions, hardware CI runners, package variants, the admin service's relation to `tierd`, kernel tracking, signing readiness, redistribution and benchmark thresholds.
