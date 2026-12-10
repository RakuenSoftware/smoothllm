# Coherent memory and NUMA policy research

Status: upstream documentation review; hardware-coherent Grace/CXL and Intel Xe USM platforms await physical hardware.

## Intel Xe and Shared System USM

Intel Compute Runtime supports Shared System USM with ordinary host pointers, CPU address mirroring, and recoverable GPU page faults on capable devices. Five-level CPU paging can exceed GPU address width on some systems (`no5lvl` is documented as a conditional workaround, never a global default).

Verify actual capability bits, `xe`/`i915` driver state, fault recovery, and 2 MiB alignment per device. Distinguish physical VRAM, kernel-usable memory, and shared system RAM so integrated GPUs are never double-counted.

## NVIDIA coherent platforms (HMM, ATS, and CDMM)

CUDA distinguishes software-coherent HMM from hardware ATS. Query `pageableMemoryAccess`, `concurrentManagedAccess`, and `hostNativeAtomicSupported` per device rather than assuming uniform migration bandwidth.

NVIDIA's R620 branch defaults to Coherent Driver-Managed Memory (CDMM) on hardware-coherent platforms, keeping GPU memory driver-managed rather than onlining it as generic NUMA RAM. On Grace Hopper/Blackwell, NVIDIA recommends disabling automatic NUMA balancing to avoid migration fault storms; test AutoNUMA per platform rather than changing SmoothKernel's global default.

## CXL memory tiers

Linux CXL reclaim can demote cold pages to slower NUMA nodes instead of swapping when `demotion_enabled` is active, guided by HMAT/CDAT distances. CXL expands capacity rather than matching VRAM bandwidth. Test demotion and `zswap` interaction only on physical CXL hardware.

## Qualification sequence

1. Record CPU/GPU virtual addressing, NUMA distances, driver branch, and coherent mode.
2. Run allocation, copy, and fault diagnostics alongside an unchanged inference baseline.
3. Isolate AutoNUMA on/off, paging/alignment options, and CDMM vs. NUMA mode one at a time.
4. Promote hardware-specific policies only after correctness, pressure, and rollback gates pass.

## Sources

- [Intel Shared System USM](https://github.com/intel/compute-runtime/blob/master/programmers-guide/SHARED_SYSTEM_USM.md) and [device memory accounting](https://github.com/intel/compute-runtime/blob/master/programmers-guide/DEVICE_MEMORY_ACCOUNTING.md)
- [NVIDIA Grace OS tuning guide](https://docs.nvidia.com/dccpu/grace-perf-tuning-guide/os-settings.html)
- [NVIDIA R620 release notes](https://docs.nvidia.com/datacenter/tesla/tesla-release-notes-620-70-06/index.html)
- [Linux CXL reclaim](https://docs.kernel.org/6.18/driver-api/cxl/allocation/reclaim.html)
