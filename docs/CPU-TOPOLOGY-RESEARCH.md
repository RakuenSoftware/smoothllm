# CPU topology, memory bandwidth, and ISA research

CPU inference decode speed is bounded by memory bandwidth, while prompt processing is bounded by SIMD throughput (AVX2, FMA, AVX-VNNI, AVX-512, AMX). SmoothKernel and SmoothLLM discover topology at runtime and never hard-code core IDs or chiplet layouts.

## Verified capabilities and measurements (2026-12-10)

- **SmoothKernel canonical AMD64 config:** Enables `X86_CPU_RESCTRL`, `RESCTRL_FS`, `PERF_EVENTS_AMD_UNCORE`, `amd_pstate`, `intel_pstate`, `SCHED_SMT`, and `SCHED_MC`. AMD BRS is disabled; Zen 2 lacks branch sampling for AutoFDO/Propeller ([KERNEL-PROFILE-TRAINING.md](KERNEL-PROFILE-TRAINING.md)).
- **Reference host (`.252`, Threadripper 3970X):** Runs `amd-pstate-epp` (`performance`) in NPS1 single-NUMA hardware-interleaved mode across 256 GiB quad-channel DDR4-3600 (115.2 GB/s theoretical). Software `numactl --interleave=all` is a no-op under NPS1; hybrid 55.86 GiB `Q8_0` offload (`-ngl 32 -t 32`) sustained **38.63 t/s** `tg128` under default `THP=madvise`.
- **Portable runtime ISA dispatch:** `GGML_BACKEND_DL` auto-selected `haswell` on Threadripper 3970X (**+144.5%** `pp64`) and `alderlake` (AVX-VNNI) on Intel i7-14700K (**+442.2%** `pp512`, **+126.5%** `tg128`).
- **C-state wakeup latency (`force_latency=10`):** Cut Radiance `c=8` TTFT `p50` by **-6.3%** (`76.92` to `72.08 ms`) on `.252`. Shipped strictly in `smoothllm-performance` so idle profiles retain deep C6 power savings.

## Remaining research levers

- **Intel hybrid P-core vs. E-core scheduling:** On Intel i7-14700K (8 P-cores + 12 E-cores), all-core `ggml` threads can stall at barriers waiting for slower E-cores. Controlled P-core-only vs. all-core A/B remains to be run on `.253`.
- **Linux `resctrl` monitoring:** Start with read-only cache occupancy and memory bandwidth monitoring (using `CAP_PERFMON` rather than relaxing `perf_event_paranoid` globally) before testing contention allocation limits.
- **Intel AMX:** Requires application `ARCH_REQ_XCOMP_PERM` and adequate alternate signal stacks; CPUID presence alone is insufficient.

## Sources

- [Linux `resctrl`](https://docs.kernel.org/7.2/filesystems/resctrl.html) and [`amd-pstate`](https://docs.kernel.org/7.2/admin-guide/pm/amd-pstate.html)
- [Linux x86 `xstate`](https://docs.kernel.org/6.18/arch/x86/xstate.html) and [perf security](https://docs.kernel.org/admin-guide/perf-security.html)
- [llama.cpp build documentation](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md)
