# Roadmap

Hardware ordering follows what we can physically qualify. A vendor moves earlier only when physical hardware and a test runner exist.

## Hardware order

1. **Dedicated AMD reference host (`.252`, qualified):** Threadripper 3970X (32C/64T, `x86-64-v3`), 256 GiB DDR4 (NPS1), 2x RX 7900 XTX (`gfx1100`, 24 GiB each), 960 GB Intel Optane NVMe. Covers ROCm/HIP, Vulkan/RADV, CPU dispatch, multi-GPU P2P, `iommu=pt`, and S3 power management. Zen 2 lacks branch sampling for AutoFDO/Propeller ([KERNEL-PROFILE-TRAINING](KERNEL-PROFILE-TRAINING.md)), so it is a validation target only for kernel PGO.
2. **Hypervisor LXC test host (`.253`, experimental):** Intel Core i7-14700K (20C/28T, `x86-64-v3` + `avx_vnni`), Intel UHD Graphics 770 (RPL-S), NVIDIA RTX 5080 (GB203, Blackwell `sm_120`, driver `620.70.10`). Runs production Proxmox VE containers, so SmoothLLM testing there stays inside temporary LXCs without rebooting the host.
3. **Next bare-metal targets:** Dedicated RTX 5080 bare-metal host for signed Secure Boot `nvidia-kernel-open-dkms`, Intel Arc A770/B580 or Core Ultra for bare-metal Xe/ANV and SYCL/Level Zero, and a Zen 4/5 or Ryzen AI Max (`gfx1151`, UMA) host for kernel PGO and unified-memory qualification.

## Milestone status (as of 2026-12-12)

| Milestone | Scope | Status |
|---|---|---|
| `0.1` | Headless `smoothiso` image, WoL + S3 auto-sleep (`smoothllm-sleepd`) + wake proxy (`smoothllm-wake`), pinned ROCm 10.2 + Mesa 26.1.6 + CPU on `gfx1100`, diagnostics CLI | **Qualified** ([results](BENCHMARK-RESULTS-0.1.md)): `18/18` gate pass on dual RX 7900 XTX; `+43.24%` HIP `tg128` over Debian 13; S3 + WoL + LKG rollback verified |
| `0.2` | Controlled OS benchmark suite, runtime manifests, `smoothllm` APT suite in `smoothapt`, local admin API | **Qualified** ([results](BENCHMARK-RESULTS-0.1.md)): Debian 13 vs. SmoothKernel baseline published; upstream `vLLM 0.35.0` (`tp=2`) qualified; `smoothllm` suite merged in `smoothapt` PR #12 |
| `0.3` | Shared kernel experiments, TuneD profiles, NVIDIA RTX 5080 CUDA `13.5` | **AMD/Kernel/TuneD complete; RTX 5080 LXC-verified:** BORE isolated (`+1.95%` Vulkan `tg128`), `iommu=pt` (`+6.8% to +9.4%` Radiance `tp=2`), `force_latency=10` (`-6.3%` `c=8` TTFT), `DPM=auto + COMPUTE` (`680.4 tok/s`), experimental Linux `7.4-rc6` + BORE + ThinLTO (`686.7 tok/s`), RTX 5080 CUDA `13.5.79` verified in PVE LXC (`935.51 t/s` `tg128`). Bare-metal RTX 5080 boot + Secure Boot DKMS remain |
| `0.4` | Userspace ISA dispatch (`glibc-hwcaps` / `GGML_BACKEND_DL`), SmoothGUI admin UI, Intel GPU qualification | **SmoothGUI, DPM controls & schema-v2 harness complete; Intel iGPU LXC-verified:** Compiled `@rakuensoftware/smoothgui` (`0.13.0`) live on `.252` with AMD GPU DPM policy (`compute_auto` / opt-in `layer_split_high`) and per-GPU PCI BDF telemetry; wake proxy streaming/burst fixes, schema-v2 serving/open-loop harness, lightweight `smoothllm-sleepd` probe (54x faster), and `.252` verification complete (`709.7 tok/s` Radiance `c=8`, `92.03 t/s` Vulkan `layer_split_high`, 3-way placement & 90 s mixed-context endurance pass — see [PERFORMANCE-PLAN](PERFORMANCE-PLAN.md#6-execution-status-and-verified-results-2026-12-12)); `GGML_BACKEND_DL` and Intel UHD 770 Mesa `26.1.6` ANV Vulkan verified in PVE LXC. Bare-metal Intel boot and SYCL/Level Zero remain |
| `0.5` | Broader hardware, multi-OS baselines, Linux `7.4` final promotion, optional OpenVINO/NPU and kernel PGO | **In progress:** `7.4-rc6` experimental lane merged in `smoothkernel` (isolated via `VARIANT=`); awaiting Linux `7.4` final, Ubuntu/CachyOS `compare-os` baselines, and end-to-end ISO VM test |
| `1.0` | Qualified distribution | Published multi-vendor support matrix, signed reproducible releases, regression gates, and tested recovery |

## Next work

1. **Publish the `smoothllm` suite on `smoothapt`:** `v0.2.66-3371e28` `.deb` packages and `smoothllm-0.2.66-amd64.iso` are published on GitHub Releases and installed on `.252`, but `https://updates.rakuensoftware.com/public smoothllm Release` currently returns no `Release` file — trigger/verify `smoothapt` ingestion for the `smoothllm` suite so `apt upgrade` picks up releases automatically.
2. **First-boot SSH verification of the installed ISO VM:** Unattended KVM install of `smoothllm-0.2.66-amd64.iso` (`smoothiso.disks=/dev/sda`) completed cleanly from scratch in **143.8 s** on `.253`; follow up by booting the installed disk with an `SSH-2.0-` banner wait to verify `firstboot.sh`, LKG snapshot creation, and `smoothllm-admin` inside the guest.
3. **Multi-OS controlled baseline (`compare-os`):** Run matched bare-metal comparisons against Ubuntu 24.04 LTS and CachyOS on `.252` using the [BENCHMARKS.md](BENCHMARKS.md) protocol.
4. **Linux `7.4` final promotion:** Once Linux `7.4` final ships, replace the experimental `cachyos-7.4-rc6` lane in `smoothkernel` with `cachyos-7.4.0`, run full cross-flavor checks (SmoothNAS, SmoothRouter, SmoothHTPC, SmoothDesktop), and promote `0.1-gfx1100.json`.
5. **Bare-metal NVIDIA and Intel qualification:** Move `0.3-rtx5080-cuda.json` and `0.4-intel-sycl-vulkan.json` from `experimental` to `qualified` once bare-metal SmoothKernel boot, signed Secure Boot DKMS, and Intel SYCL/Level Zero pass.

## Deferred items

- **Secure Boot signing:** Release signing keys and `smooth-secureboot` integration are not yet wired into CI ([BUILD-PACKAGING-RESEARCH](BUILD-PACKAGING-RESEARCH.md)).
- **BTF and `sched_ext`:** Evaluated in Milestone 0.3 and kept disabled in production SmoothKernel. BORE (`sched_bore=1`) already delivers the measured `+1.95%` Vulkan scheduling gain without BTF or BPF LSM overhead.
- **Intel hybrid P-core vs. E-core scheduling (settled 2026-12-12):** Controlled A/B on `.253` (i7-14700K, `gemma-4-E4B-it-Q6_K.gguf`) showed unpinned `-t 16` (`212.96 t/s` `pp128`, `8.95 t/s` `tg64`) beats static P-core `taskset` pinning (`147.32 t/s` `pp128`, `8.59 t/s` `tg64`) by **+44.6%**, while `-t 20`/`28` regresses both. Do not force P-core affinity; cap `-t` at 8–16 and let Linux 7.x's hybrid scheduler place threads ([PERFORMANCE-PLAN](PERFORMANCE-PLAN.md#6-execution-status-and-verified-results-2026-12-12)).

## Open decisions

Driver pin cadence, hardware CI runner ownership, whether `smoothapt` adds a dedicated `smoothllm-kernel` channel, and whether `smoothllm-admin` ever merges with SmoothNAS `tierd`.
