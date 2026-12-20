# CPU topology, memory bandwidth, and ISA research

CPU inference decode speed is bounded by memory bandwidth, while prompt processing is bounded by SIMD throughput (AVX2, FMA, AVX-VNNI, AVX-512, AMX). SmoothKernel and SmoothLLM discover topology at runtime and never hard-code core IDs or chiplet layouts.

```mermaid
flowchart LR
    subgraph Planning["smoothllm.ram_banks (default 16 banks, 2 MiB aligned)"]
        P["probe_l3_domains() -> 8 CCXs"] --> W["choose_optimal_workers(16, 8) = 8T (1/CCX)"]
    end
    subgraph Spread["OMP_PROC_BIND=spread OMP_PLACES=cores"]
        C0["CCD 0 (CCX 0-1): 2 workers -> Banks 0..3"]
        C1["CCD 1 (CCX 2-3): 2 workers -> Banks 4..7"]
        C2["CCD 2 (CCX 4-5): 2 workers -> Banks 8..11"]
        C3["CCD 3 (CCX 6-7): 2 workers -> Banks 12..15"]
    end
    W --> C0 & C1 & C2 & C3
    C0 & C1 & C2 & C3 --> IO["I/O Die: 4x GMI2 links -> Quad-Channel DDR4-3600 (86.06 GB/s NTA / 87.22 GB/s NT copy)"]
```

```mermaid
xychart-beta
    title "Threadripper 3970X 2 GiB Host RAM Bandwidth (GB/s, 16 Banks)"
    x-axis ["Close-Packed 16T", "Spread 16T", "Spread 8T + 1024B NTA", "Spread 16T NT Copy"]
    y-axis "GB/s" 60 --> 95
    bar [70.13, 83.46, 86.06, 87.22]
```

## Verified capabilities and measurements (updated 2026-12-20)

- **SmoothKernel canonical AMD64 config:** Enables `X86_CPU_RESCTRL`, `RESCTRL_FS`, `PERF_EVENTS_AMD_UNCORE`, `amd_pstate`, `intel_pstate`, `SCHED_SMT`, and `SCHED_MC`. AMD BRS is disabled; Zen 2 lacks branch sampling for AutoFDO/Propeller ([KERNEL-PROFILE-TRAINING.md](KERNEL-PROFILE-TRAINING.md)).
- **Reference host (`.252`, Threadripper 3970X):** Runs `amd-pstate-epp` (`performance`) in NPS1 single-NUMA hardware-interleaved mode across 256 GiB quad-channel DDR4-3600 (115.2 GB/s theoretical, 4 CCDs / 8 L3 CCXs × 16 MiB = 128 MiB L3). Software `numactl --interleave=all` is a no-op under NPS1; hybrid 55.86 GiB `Q8_0` offload (`-ngl 32 -t 32`) sustained **38.63 t/s** `tg128` under default `THP=madvise`.
- **16-bank RAM striping & CCX-spread bandwidth sweep (`.252`, 2026-12-20, 2 GiB working set >> 128 MiB L3, `bench/experiments/ram_bank_bench.c`):**
  - Defaulting to **16 logical 2 MiB-aligned RAM banks** (`src/smoothllm/ram_banks.py`, configurable `1..64`, e.g. `48` for 6/12-channel servers) evenly divides `1, 2, 4, 8, 16`-channel / NUMA topologies with zero penalty vs. 1/4/8 banks (`83.46` vs. `83.25 GB/s` at 16T).
  - **CCX spread (`OMP_PROC_BIND=spread OMP_PLACES=cores`) vs. packed (`close`):** Spreading workers across all 4 CCDs / 8 CCXs lifted 16-bank read bandwidth from **`70.13 GB/s`** (`close`, 2 GMI2 links saturated) to **`83.46 GB/s`** (**+19.0%**) and non-temporal copy (`_mm256_stream_si256`) from `77.36` to **`87.22 ± 0.07 GB/s`** (**+12.7%**).
  - **1 worker/CCX + `1024 B` `_MM_HINT_NTA` prefetch (8-way AVX2 unroll):** Peaked at **`86.06 GB/s`** median (**`86.18 GB/s`** max, **+22.7%** over `close` and **+2.6 to +3.8 GB/s** over prior 4-way peak) with `16` banks and `8` threads (`2 banks/thread`). Non-divisor thread counts (`12T` → `75.40 GB/s`, `24T` → `63.99 GB/s`) suffer bank-straggler imbalance, so `plan_ram_banks()` selects the largest divisor of `ram_banks` `<= l3_domains`.
- **Portable runtime ISA dispatch:** `GGML_BACKEND_DL` auto-selected `haswell` on Threadripper 3970X (**+144.5%** `pp64`) and `alderlake` (AVX-VNNI) on Intel i7-14700K (**+442.2%** `pp512`, **+126.5%** `tg128`).
- **C-state wakeup latency (`force_latency=10`):** Cut Radiance `c=8` TTFT `p50` by **-6.3%** (`76.92` to `72.08 ms`) on `.252`. Shipped strictly in `smoothllm-performance` so idle profiles retain deep C6 power savings.

## Remaining research levers

- **Intel hybrid P-core vs. E-core scheduling (settled 2026-12-12):** Controlled A/B on `.253` (i7-14700K, `gemma-4-E4B-it-Q6_K.gguf`) showed unpinned `-t 16` (`212.96 t/s` `pp128`, `8.95 t/s` `tg64`) beat static P-core `taskset` pinning (`147.32 t/s` `pp128`, `8.59 t/s` `tg64`) by **+44.6%** ([PERFORMANCE-PLAN.md](PERFORMANCE-PLAN.md#6-execution-status-and-verified-results-2026-12-12)). Do not force P-core affinity; cap `-t` at 8 to 16.
- **Linux `resctrl` monitoring:** Start with read-only cache occupancy and memory bandwidth monitoring (using `CAP_PERFMON` rather than relaxing `perf_event_paranoid` globally) before testing contention allocation limits.
- **Intel AMX:** Requires application `ARCH_REQ_XCOMP_PERM` and adequate alternate signal stacks; CPUID presence alone is insufficient.

## Sources

- [Linux `resctrl`](https://docs.kernel.org/7.2/filesystems/resctrl.html) and [`amd-pstate`](https://docs.kernel.org/7.2/admin-guide/pm/amd-pstate.html)
- [Linux x86 `xstate`](https://docs.kernel.org/6.18/arch/x86/xstate.html) and [perf security](https://docs.kernel.org/admin-guide/perf-security.html)
- [llama.cpp build documentation](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md)
