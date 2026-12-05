# Shared-memory accelerators and kernel release qualification

Status: vendor documentation review, no physical qualification.

## AMD UMA
AMD documents Ryzen AI Max gfx1151 KFD fixes 7f26af7 and 7445db6, present in upstream stable 6.18.4 or later per its RDNA3.5 optimization guide. Verify ancestry/content in the actual SmoothKernel source, not version alone. AMD recommends a small firmware VRAM carveout (e.g. 0.5 GB) and flexible GTT allocations for compatible AI frameworks. TTM pages_limit is in host pages, not bytes; use actual page size. AMD SMI documents GTT configuration and firmware-dependent UMA carveout support (kernel >=7.0 or backport, compatible VBIOS). Earlier amd-ttm helper is also documented. Detect actual supported interfaces and tool versions. Changes require reboot; preserve rollback and OS memory headroom. A limit is not a reservation or guarantee of allocation. Do not double-count UMA as RAM plus VRAM. Test HIP/Vulkan separately, large allocation, pressure, CPU/GPU bandwidth contention, suspend/reset, boot and recovery. No universal carveout or percentage default. SmoothGUI can expose diagnostics and explicit administrator settings, not model placement.

## NVIDIA kernel and runtime release policy
Open modules recommended for Turing+; Blackwell requires open modules in NVIDIA 570 documentation. Older GPUs need compatible proprietary legacy branches; do not promise latest CUDA on them. Open modules still require matched proprietary userspace/GSP. NVIDIA documents HMM, DMA-BUF CUDA allocations and CPU affinity for GPU fault handlers as open-module features in that branch; verify current branch and hardware restrictions. CUDA toolkit host compiler support is distinct from kernel module compiler compatibility. Keep compatible compiler packages available without globally replacing Debian toolchain. Forward compatibility packages have feature and hardware restrictions; never treat as universal driver substitution.

## Promotion
Qualify each kernel/config/compiler + driver + firmware + runtime tuple. Build signed modules against packaged headers, boot with Secure Boot, verify module load and compute, test UVM allocations, pressure, reset and sustained inference, then upgrade and rollback. DKMS build success alone insufficient. Keep stable shared kernel and experimental suite distinct; if newest kernel fails, retain last qualified shared build with timely security maintenance, not a permanent SmoothLLM fork. Do not automatically promote experimental kernels or silently downgrade driver. Test other Smooth flavors and ZFS. Separate driver branch pinning from toolkit versions; use signed repository snapshots and record exact package manifests.

## References
- https://rocm.docs.amd.com/en/latest/reference/system-optimization/rdna3-5.html
- https://rocm.docs.amd.com/projects/amdsmi/en/latest/how-to/amdsmi-cli-tool.html
- https://rocm.docs.amd.com/en/docs-7.2.0/how-to/system-optimization/strixhalo.html
- https://download.nvidia.com/XFree86/Linux-x86_64/570.181/README/kernel_open.html
- https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/latest/kernel-modules.html
- https://docs.nvidia.com/cuda/cuda-installation-guide-linux/
- https://docs.nvidia.com/deploy/cuda-compatibility/latest/forward-compatibility.html

Outstanding: verify exact KFD commits in built source, Intel UMA and NVIDIA coherent-memory platform qualification, physical runners and package closure. No production changes.
