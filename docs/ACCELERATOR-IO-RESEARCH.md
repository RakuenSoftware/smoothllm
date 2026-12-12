# Accelerator memory, PCIe peer DMA, and model I/O

Multi-GPU tensor parallelism moves small activation buffers across PCIe on every transformer layer. Use the [PCIe experiment](PERFORMANCE-PLAN.md#3-quantify-the-pcie-penalty) to separate per-layer synchronization delays from bulk transfer limits.

```mermaid
flowchart LR
    NVMe["Optane 960 GB NVMe (2.53 GiB/s)"] --> RAM["256 GiB DDR4 (NPS1, 4-ch interleaved)"]
    RAM -->|"H2D: 13.06 -> 14.01 GB/s (+7.3% with iommu=pt)"| G0["RX 7900 XTX #0 (24 GiB VRAM, Gen4 x8 negotiated, x16 capable)"]
    G0 <-->|"P2P D2D: 13.25 -> 14.22 GB/s (+7.3% with iommu=pt)"| G1["RX 7900 XTX #1 (24 GiB VRAM, PCIe 4.0 x16)"]
```

The diagram shows the IOMMU comparison rates. A separate [link audit, section 6](BENCHMARK-RESULTS-0.1.md) found GPU 0 at x8 and GPU 1 at x16. The throughput effect of restoring x16 is still unknown.

## Settled measurements (2026-12-10, `.252`)

- **IOMMU passthrough (`iommu=pt`):** Switching AMD-Vi from `Translated` to `Passthrough` raised `GPU0 -> GPU1` P2P bandwidth from `13.25` to **14.22 GB/s** (**+7.3%**) and pinned H2D from `13.06` to **14.01 GB/s** (**+7.3%**). On lockstep `tp=2` Radiance (`qwen4-iq6r`), that cut per-layer all-reduce overhead and raised throughput **+6.8% to +9.4%** (`c=1` to `c=8`). Shipped in `iso/hooks/configure.sh`.
- **Optane 960 GB cold read-ahead:** Testing `read_ahead_kb` at `512`, `4096`, and `16384 KiB` on a `20.27 GiB` GGUF shard with dropped caches produced **2.53 GiB/s** (`8.01 s`) at every setting. Optane already saturates its hardware read ceiling; Radiance's ~`0.8 GB/s` load time (`64.4 s`) is CPU-side pinned-RAM unpacking, not block I/O.
- **Hybrid 55.86 GiB MoE offload THP A/B:** Spilling `Qwen4-35B-A3B-Unbound-Q8_0` (`-ngl 32`) into 256 GiB DDR4 yielded `38.63 ± 0.18 t/s` (`madvise`), `38.53 ± 0.32 t/s` (`always`), and `38.88 ± 0.12 t/s` (`never`). Kept `THP=madvise`.

## GPU virtual memory and submission

`amdgpu` exposes `vm_fragment_size`, `vm_update_mode`, `sched_jobs`, `sched_hw_submission`, `rebar`, and `svm_default_granularity`. Treat all of them as controlled research knobs rather than defaults. `gttsize` is deprecated; do not carry forward old large-GTT recipes.

HMM and SVM provide shared virtual address space and page migration, not unified physical bandwidth. Resizable BAR enlarges the CPU-visible aperture without increasing VRAM capacity or guaranteeing peer access.

## PCIe peer DMA and storage guardrails

Kernel `PCI_P2PDMA` requires cooperating drivers and compatible root-complex routing. Never disable PCIe ACS to force peer routing; verify actual peer capability at runtime (`torch.cuda.can_device_access_peer(0, 1)` returned `True` on `.252` with ACS intact).

For storage, separate cold load, warm page-cache load, GPU upload, and steady-state decode. `MADV_POPULATE_READ`, `fadvise`, `io_uring`, and NVIDIA GPUDirect Storage (`cuFile`) are application-level interfaces. SmoothLLM does not inject preloaders or intercept application I/O.

## Sources

- [Linux `amdgpu` module parameters](https://docs.kernel.org/gpu/amdgpu/module-parameters.html)
- [Linux PCI P2PDMA](https://docs.kernel.org/driver-api/pci/p2pdma.html) and [HMM](https://docs.kernel.org/mm/hmm.html)
- [NVIDIA GPUDirect Storage overview](https://docs.nvidia.com/gpudirect-storage/overview-guide/functional-overview.html)
- [`madvise(2)`](https://man7.org/linux/man-pages/man2/madvise.2.html)
