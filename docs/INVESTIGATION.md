# Feasibility investigation index

This document tracks SmoothLLM's six research workstreams from initial desk audit through physical bare-metal qualification. Scope and guardrails live in [SCOPE.md](SCOPE.md).

## Workstream status (2026-12-10)

| Workstream | Core question | Current status |
|---|---|---|
| **Shared kernel** | Does SmoothKernel beat stock Debian 13 on unmodified inference? | **Measured:** `+43.24%` HIP `tg128`, `+1.95%` Vulkan `tg128` via BORE, `7.4-rc6` + BORE + ThinLTO verified ([results](BENCHMARK-RESULTS-0.1.md)) |
| **Native compute** | Can pinned vendor repos coexist cleanly on Debian 13 without DKMS/ABI drift? | **Qualified on AMD (`0.1-gfx1100`); LXC-verified on RTX 5080 and Intel UHD 770** ([CHANNELS.md](CHANNELS.md)) |
| **Userspace dispatch** | Do CPU ISA variants beat generic `x86-64` without forking Debian libraries? | **Measured:** `GGML_BACKEND_DL` delivers `+144.5%` AMD `pp64` and `+442.2%` Intel `pp512` ([USERSPACE-ABI-RESEARCH.md](USERSPACE-ABI-RESEARCH.md)) |
| **System defaults** | Which OS/TuneD/IOMMU knobs beat run-to-run variance? | **Measured:** `iommu=pt` (`+6.8% to +9.4%` Radiance `tp=2`), `DPM=auto + COMPUTE` (`680.4 tok/s`), `force_latency=10` (`-6.3%` `c=8` TTFT); THP/preempt/read-ahead/coalescing kept default ([PERFORMANCE.md](PERFORMANCE.md)) |
| **Distribution** | Does the headless installer, APT suite, SmoothGUI UI, and S3/WoL stack work end-to-end? | **Live on `.252`:** `smoothllm-admin` + compiled SmoothGUI, `smoothllm-sleepd` + `smoothllm-wake`, `smoothapt` `smoothllm` suite; ISO VM install test pending |
| **Multi-OS benchmarking** | How does SmoothLLM compare against Debian, Ubuntu, and CachyOS? | **Debian 13 baseline complete;** Ubuntu 24.04 and CachyOS `compare-os` runs pending |

## Key architectural lessons

- **Keep engines unmodified:** `llama.cpp`, `vLLM`, and Radiance handle device selection, NUMA, tensor splits, and KV caching directly. Hold those settings fixed when measuring OS changes.
- **Profile before tuning:** Separate kernel scheduler wait, PCIe DMA translation (`iommu=pt`), GPU DPM clock policy (`DPM=auto + COMPUTE`), and storage read-ahead. Most traditional server tuning knobs (THP `always`, `preempt=lazy`, NIC coalescing, Optane read-ahead) measured within noise on inference.
- **Send application fixes upstream:** SmoothLLM owns the operating environment, never private engine forks.

## References

- [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel)
- [AMD ROCm compatibility](https://rocm.docs.amd.com/en/latest/compatibility/compatibility-matrix.html)
- [NVIDIA CUDA compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/)
- [Intel Compute Runtime](https://github.com/intel/compute-runtime)
- [llama.cpp](https://github.com/ggml-org/llama.cpp) and [vLLM](https://github.com/vllm-project/vllm)
- [CachyOS kernel patches](https://github.com/CachyOS/kernel-patches)
