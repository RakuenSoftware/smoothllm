# Bare-metal performance design

Status: research hypotheses, not benchmark results ([evidence standard](SCOPE.md#evidence-standard)). Optimize the OS so unmodified inference applications ([targets](SCOPE.md#application-targets)) benefit.

## Shared kernel

SmoothKernel already supplies BORE, dynamic preemption, HZ=1000, NUMA, cache scheduling, THP/HugeTLB, HMM, KFD, IOMMU, DMA-BUF, BPF and PSI. Verify generated configurations and patch revisions. Investigate relevant CachyOS and other upstream performance patches, kernel compiler optimization (including LTO/PGO where supported), and effects on other Smooth flavors.

BORE is an EEVDF-derived burst-aware CPU scheduler. Test whether dispatch and synchronization latency improve TTFT and tail latency under contention, hybrid inference and concurrent workloads. Dedicated GPU-bound decoding may see little change; sustained CPU inference can trade latency for throughput. Compare matched BORE on/off kernels, then isolate preemption, timer frequency, cache-aware scheduling and alternative sched_ext policies. No claimed gains before measurement.

Evaluate PCI_P2PDMA, CGROUP_DMEM, IOMMUFD (disabled in the inspected AMD64 config), BTF retention for eBPF diagnostics and sched_ext (production SmoothKernel has neither; not needed for inference, see [VM validation](BUILD-PACKAGING-RESEARCH.md#smoothkernel-boot-validation-in-a-vm-2026-12-06)), DMA-BUF, NUMA locality, IRQ affinity, housekeeping cores and full tickless support. PCI P2P support does not guarantee vendor peer access; device-memory accounting depends on drivers. Evaluate GPU memory migration, Xe compute preemption and PCIe transfers. CXL is longer-term research. See [guardrails](SCOPE.md#safety-guardrails-for-defaults).

## Optimized userspace

Investigate glibc, allocators (e.g. jemalloc/mimalloc where compatible), BLAS and mathematical libraries, GCC/LLVM, GPU compiler infrastructure, Mesa and Vulkan. Compare stock packages with architecture-specific builds, PGO/LTO and upstream optimizations. Maintain ABI compatibility, reproducibility, security update cadence and generic fallbacks. Do not globally preload allocators or replace critical libraries without qualification.

Keep the shared kernel broadly compatible: it builds for generic x86-64 (`-march=x86-64`, v1) today, and any v3 kernel would be a measured experimental variant first. Evaluate userspace x86-64-v3/v4, Zen family targets, Intel AMX where supported, ARM64 NEON/SVE. Check CPU and OS feature support before selecting packages; prefer runtime dispatch when practical. Optional optimized inference application packages must retain upstream behavior and be benchmarked separately from OS-only changes.

## System defaults

- CPU: governor/boost, SMT, cache locality, NUMA, cgroup weights, IRQ and housekeeping affinity; avoid blanket pinning.
- Memory: first-touch, THP madvise versus always, explicit huge pages where supported, reclaim, swap, pinned memory budgets, pressure monitoring and sufficient OS reserve.
- GPU: supported power/clock profiles, thermal limits, device permissions and PCIe topology; no default overclocking.
- Storage: NVMe/Optane, read-ahead, I/O scheduler, mmap and page cache behavior, optional ZFS ARC limits and snapshots; avoid starving inference memory.
- Services: minimize idle CPU/RAM usage; keep the admin service and diagnostics outside inference execution.
- Telemetry: sampled scheduler wait, GPU submission/fence latency, faults, migrations, transfer bandwidth, power and thermal throttling.

## Hardware-specific research

Intel hybrid CPUs: compare P-core/E-core affinity and all-core policies; test BORE with hardware feedback and asymmetric scheduling. Integrated GPUs share system memory capacity and bandwidth; measure contention. Qualify AMX and OpenVINO NPU support without requiring applications to use them.

Reference workstation class: Threadripper 3970X, 256 GB quad-channel DDR4-3600 (115.2 GB/s theoretical), dual RX 7900 XTX (24 GB each), Optane storage. RAM and VRAM are distinct pools, not 304 GB of unified memory. Measure NUMA bandwidth, host/device and peer transfers, model loading and hybrid inference with fixed application settings. Model placement remains the application's responsibility.

## System profiles and calibration

Optional latency, throughput and efficiency profiles change OS-level settings only. Discover topology via sysfs/hwloc and vendor APIs; measure bandwidth, transfers and representative inference; validate and persist bounded system policies keyed by hardware/kernel/runtime revision. Recalibrate after relevant changes, retain manual overrides and rollback. Do not select models, rewrite tensor placement or control inference requests.
