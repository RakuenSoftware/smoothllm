# Accelerator memory and model I/O research

Status: upstream documentation research; no physical tests or production changes.

## GPU virtual memory and submission
AMDGPU documents vm_fragment_size, vm_update_mode, sched_jobs, sched_hw_submission, rebar, svm_default_granularity and ASIC-specific user_queue. These are research candidates, not recommended defaults. Check exact pinned driver source and whether HIP/KFD or Vulkan DRM paths actually consume each parameter; HSA queues and DRM user queues differ. gttsize is deprecated; do not adopt old large-GTT tuning recipes. Preserve automatic ASIC defaults unless controlled experiments show benefit. Measure allocation failures, page faults, migration, fence latency, throughput, resets and correctness. HMM/SVM provides address-space and migration infrastructure, not unified physical bandwidth or automatic application offload.

## PCIe and peer DMA
Kernel PCI P2PDMA requires cooperating drivers and compatible routing; same-root/switch topology and ACS behavior matter, cross-root forwarding is not universally supported. Enable experimentally only after checking Kconfig dependencies and driver consumers. Do not disable ACS/IOMMU or force unsafe routing. Record PCI BDF, NUMA node, negotiated link width/speed, BAR aperture, firmware settings and runtime peer-access results. Compare direct peer versus staged copies, pinned/pageable buffers and concurrent transfers. Resizable BAR changes CPU-visible aperture, not VRAM capacity or guaranteed peer access. Device memory cgroups require actual driver support; do not promise universal VRAM quotas.

## Model loading and storage
Separate cold model loading, warm page-cache loading, GPU upload and steady-state inference. Compare ext4/XFS/Btrfs and optional ZFS with identical storage, file contents and durability settings; measure mmap faults, block I/O, CPU cost, cache residency and peak RAM. Evaluate per-device read_ahead_kb and none/mq-deadline where available; avoid global large readahead and production drop_caches. Use disposable benchmark hosts for cold-cache controls. MADV_POPULATE_READ and fadvise are application interfaces, not transparent global tuning. io_uring likewise requires application/library adoption. Do not build a model preloader or intercept application I/O. Evaluate ZFS ARC limits against available RAM and avoid claiming page-cache behavior is identical across filesystems.

NVIDIA GPUDirect Storage can bypass host bounce buffers but requires cuFile/cuObject-aware applications, supported hardware/filesystems and compatible driver stack; some local NVMe paths on CUDA 12.8+ do not require nvidia-fs. Compatibility mode may stage through host memory. Do not promise GDS for arbitrary consumer GPUs or ordinary mmap applications. Qualify optional GDS packages only for applications already supporting them; verify direct path using vendor diagnostics. Keep standard storage path first-class.

## Experiment order
1. Read-only topology and driver diagnostics; verify peer access and transfer bandwidth.
2. Cold/warm load baseline and GPU upload timing; compare filesystem and readahead settings individually.
3. Controlled GPU memory pressure and host pinned-memory tests; capture faults, migration and resets.
4. Only then evaluate driver parameter changes, PCI P2PDMA or optional GDS on supported hardware.
5. Repeat unchanged application workloads and retain only measured, safe OS improvements.

## Sources
- https://docs.kernel.org/gpu/amdgpu/module-parameters.html
- https://docs.kernel.org/driver-api/pci/p2pdma.html
- https://docs.kernel.org/mm/hmm.html
- https://docs.nvidia.com/gpudirect-storage/overview-guide/functional-overview.html
- https://docs.nvidia.com/gpudirect-storage/design-guide/application-suitability.html
- https://man7.org/linux/man-pages/man2/madvise.2.html

Outstanding: exact driver source audit, physical GPU and storage benchmarks, GDS support matrix and generated kernel config validation. No application middleware or kernel modifications.
