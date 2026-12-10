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
| 0.3 | Shared kernel experiments (SmoothKernel variants) and TuneD profiles. NVIDIA CUDA (RTX 5080, open modules, signed DKMS on SmoothKernel) | **AMD/Kernel/TuneD complete 2026-12-10** ([results](BENCHMARK-RESULTS-0.1.md)): BORE isolated (`+1.95%` Vulkan `tg128`, neutral on HIP); BTF/`sched_ext` kept disabled; TuneD A/B verified (`+1.21%` `tg128` on `smoothllm-performance`). Bare-metal RTX 5080 CUDA awaits physical GPU |
| 0.4 | Optimized userspace variants (glibc-hwcaps), admin UI on SmoothGUI. Intel SYCL/Level Zero if hardware is available | **SmoothGUI & `x86-64-v3` complete 2026-12-10** ([results](BENCHMARK-RESULTS-0.1.md)): `ui-smoothgui` consumes `@rakuensoftware/smoothgui` (`0.13.0`); `glibc-hwcaps/x86-64-v3` verified (`+127.9%` CPU `pp64`, `+4.6%` `tg16`). Intel SYCL awaits physical Intel GPU |
| 0.5 | Broader hardware and application qualification. Optional OpenVINO/NPU. Kernel PGO if a profiling host exists | Native upstream application compatibility and sustained-load tests |
| 1.0 | Qualified distribution | Published support matrix, reproducible signed releases, regression gates and recovery |

## Immediate work

1. **SmoothKernel experimental variants.** Merged in [SmoothKernel #35](https://github.com/RakuenSoftware/smoothkernel/pull/35): isolated variant releases, versions, build and output directories; no `linux-libc-dev` or metapackages; BORE/HZ/preemption/compiler/LTO/fragment knobs with resolved-config assertions; pinned RC sources; build manifests. A full variant build (`VARIANT=bore-off KERNEL_BORE=0`, 7.2.15-89) succeeded on 2026-12-06, with packaged config, manifest and Debian version ordering verified. Production SmoothKernel and the bore-off variant boot, roll back and rebuild ZFS and NVIDIA 620 DKMS in a VM ([results](BUILD-PACKAGING-RESEARCH.md#smoothkernel-boot-validation-in-a-vm-2026-12-06)).
2. **ROCm, Mesa and CUDA channels.** Debian's own ROCm 5.7/6.1 computes correctly but is too old for current llama.cpp HIP. AMD's ROCm 10.2 (native Debian 13 repository), Mesa 26.1 (trixie-backports) and NVIDIA CUDA 13.5 (NVIDIA's `debian13` repository) all run current llama.cpp correctly with no rebuilds ([ROCm/Mesa](BUILD-PACKAGING-RESEARCH.md#amd-rocm-102-and-mesa-261-2026-12-06), [CUDA](BUILD-PACKAGING-RESEARCH.md#nvidia-cuda-135-on-the-rtx-5080-2026-12-06), [channel plan](GPU-COMPATIBILITY.md#tracking-current-mesa-firmware-and-rocm)). Channel packages are built and checked against the live vendor repositories ([CHANNELS](CHANNELS.md)); next, smoothapt publishes them in a `smoothllm` suite.
3. **Kernel tracking decision.** Choose between pinning and a qualified channel ([ARCHITECTURE](ARCHITECTURE.md#kernel-tracking)).

## Deferred

Known and accepted, not current priorities (2026-12-06):

- **Bare-metal boot and benchmarks on the reference workstation.** These cover the GPU boot of SmoothKernel and its variants, the stock-Debian vs SmoothKernel baseline, and HIP vs Vulkan with realistic models. They need a maintenance window or dedicated disk.
- **Secure Boot.** Release signing secrets and `smooth-secureboot` are not in place ([findings](BUILD-PACKAGING-RESEARCH.md#smoothkernel-boot-validation-in-a-vm-2026-12-06)).
- **BTF and sched_ext.** Not needed for inference; revisit with the 0.3 scheduler experiments.
- **Radiance.** Kept as an unidentified target ([SCOPE](SCOPE.md#application-targets)).

## Open decisions

Exact driver versions, hardware CI runners, package variants, the admin service's relation to `tierd`, kernel tracking, signing readiness, redistribution and benchmark thresholds.
