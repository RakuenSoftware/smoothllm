# Coherent memory and NUMA policy research

Status: upstream documentation research, not hardware qualification.

## Intel Xe and USM
Intel Compute Runtime documents Shared System USM with ordinary system pointers, CPU address mirroring and recoverable GPU faults. Capability is per device/runtime; older ordinary system allocation paths may support copies only. Five-level CPU paging can exceed GPU address width; upstream documents no5lvl as a conditional workaround. Do not disable globally. Verify Xe/i915, kernel config, runtime version, actual capability bits, fault recovery and allocation alignment. Compare 2 MiB aligned allocations in diagnostic tests; do not globally preload allocator helpers. Distinguish physical VRAM, kernel usable, runtime advertised and currently free memory; avoid double counting integrated memory.

## NVIDIA coherent platforms
CUDA distinguishes software-coherent HMM from hardware ATS. Query pageableMemoryAccess, concurrentManagedAccess, pageableMemoryAccessUsesHostPageTables, directManagedMemAccessFromHost and hostNativeAtomicSupported independently. Coherent addressing does not imply uniform bandwidth or all allocations migrating. NVIDIA Grace guide recommends disabling automatic NUMA balancing for Grace Hopper/Blackwell due to induced faults; SmoothKernel currently enables it by default. Compare hardware-specific policies on conventional CUDA and CPU/hybrid systems. Grace guide recommends swap capacity in certain NUMA-mode migration scenarios; do not generalize to CDMM or consumer GPUs.

NVIDIA R620 release notes describe CDMM as default on hardware-coherent platforms; GPU memory is driver-managed rather than onlined as generic NUMA memory. NUMA mode remains supported. Record driver branch and mode; test upgrade/rollback, memory pressure and reporting. Do not assume older driver defaults or apply generic RAM accounting to coherent platforms. ARM64 platform boot, firmware, kernel and userspace qualification remain separate from amd64.

## Memory tiers
Linux CXL reclaim can prefer demotion to slower NUMA nodes over swap when demotion_enabled is set. HMAT/CDAT topology data informs tier selection. Test only on actual supported hardware, check cpuset limitations and zswap interaction, measure faults, migrations, latency and bandwidth. CXL is capacity expansion, not a substitute for VRAM bandwidth. No automatic demotion policy for all systems.

## Experiment plan
1. Record CPU/GPU virtual addressing, memory pools, NUMA distances, driver capabilities and mode.
2. Run diagnostic allocation/copy/fault tests and unchanged inference baseline.
3. Compare AutoNUMA on/off, locality and pressure with fixed application settings.
4. On supported Intel hardware test paging compatibility and alignment independently; on coherent NVIDIA compare supported CDMM/NUMA modes with reboot and recovery.
5. On CXL hardware compare demotion off/on and swap/zswap separately.
6. Publish raw results and only promote hardware-specific defaults after correctness and stability gates.

## Sources
- https://github.com/intel/compute-runtime/blob/master/programmers-guide/SHARED_SYSTEM_USM.md
- https://github.com/intel/compute-runtime/blob/master/programmers-guide/DEVICE_MEMORY_ACCOUNTING.md
- https://docs.nvidia.com/dccpu/grace-perf-tuning-guide/os-settings.html
- https://docs.nvidia.com/cuda/cuda-programming-guide/02-basics/understanding-memory.html
- https://docs.nvidia.com/datacenter/tesla/tesla-release-notes-620-70-06/index.html
- https://docs.kernel.org/6.18/driver-api/cxl/allocation/reclaim.html

No kernel changes, package builds or physical tests performed. No inference middleware.
