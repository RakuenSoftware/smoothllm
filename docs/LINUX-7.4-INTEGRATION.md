# Linux 7.4 integration and promotion

Linux `7.4` final is now the production SmoothKernel baseline (`v7.4-b7e1cfb`, kernel release `7.4.0-96-smoothkernel`, OpenZFS `2.4.5-96`), promoted from the `7.4-rc6` experimental `VARIANT=` qualification lane once mainline `7.4` released and both OpenZFS `2.4.5` and SmoothNAS `smoothfs v0.3.6` DKMS built cleanly on `amd64` and `arm64`.

```mermaid
flowchart LR
    Src["linux-7.4.tar.xz (Mainline Final)"] --> SK["SmoothKernel v7.4-b7e1cfb (7.4.0-96-smoothkernel + OpenZFS 2.4.5-96)"]
    SF["smoothfs v0.3.6 (Linux 7.4 VFS compat)"] --> APT["smoothapt (public/common + public/smoothnas)"]
    SK --> APT
    APT --> Flavors["SmoothNAS / SmoothRouter (Auto-ingest)"]
    SK --> SLLM["SmoothLLM (Pinned 7.4.0-96-smoothkernel)"]
```

## Upstream snapshot (refreshed 2026-12-24)

- **Mainline (final):** Linux **`7.4`** (`https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-7.4.tar.xz`, `SHA256: 59e4a4492710120c2bbbb4308a230137d40e5c3addfda656ef443153f02c5db6`, released `2026-12-20`).
- **Published SmoothKernel release:** **`v7.4-b7e1cfb`** ([RakuenSoftware/smoothkernel#39](https://github.com/RakuenSoftware/smoothkernel/pull/39), merged `b7e1cfbc1b0c`, kernel release `7.4.0-96-smoothkernel`, deb version `7.4-96`). Replaces `cachyos-7.4-rc6` with `patches/cachyos-7.4.0/` (`CachyOS/kernel-patches@54512f71`, BORE `7.0.4`), refreshes `nobara-picks/0001`, adds `patches/post-nobara-7.4.0/`, refreshes `configs/smooth-amd64.config`, and updates `scripts/follow-stable.sh` for 2-component `x.y` (`7.4 -> 7.4.1`) releases.
- **OpenZFS gating lane:** OpenZFS `2.4.5` (`2.4.5-96`) + `patches/zfs-2.4.5/` (backporting upstream OpenZFS PR #19507 & #20358 Linux `7.4` compatibility: `PG_private`, `PageWriteback()`, `<linux/umh.h>`, `const struct mnt_idmap *`, `META` `Linux-Maximum: 7.4`; CI `check-zfs-dkms` and `check-headers-dkms-order` passed on both `amd64` and `arm64`).
- **SmoothNAS `smoothfs` DKMS release:** **`v0.3.6`** (`65c74a130a385983795beee4c448b164e810471b`, [RakuenSoftware/smoothfs#211](https://github.com/RakuenSoftware/smoothfs/pull/211)–[#213](https://github.com/RakuenSoftware/smoothfs/pull/213)), adding Linux 7.3/7.4 VFS compatibility (`const struct mnt_idmap *` + `inode_operations->create()` without `bool excl`), live in `smoothapt` `public/smoothnas`.
- **Stack ingestion:** SmoothNAS and SmoothRouter dynamically consume `linux-image-smoothkernel` / `linux-headers-smoothkernel` from `smoothapt` `public/common`; SmoothLLM explicitly pins `v7.4-b7e1cfb` / `7.4.0-96-smoothkernel` in `iso/smoothkernel-version`, `iso/product.env`, and `tuples/*.json`.

## 7.2-to-7.4 patch audit (verified on `7.4-rc6`)

All 9 patches from SmoothKernel's 7.2 stack were audited and built against `linux-7.4-rc6` on `.252`, and the experimental `patches/cachyos-7.4-rc6/` lane is submitted in SmoothKernel PR #38:

| Patch lane | Patch | 7.4 source | Status on `7.4-rc6` |
|---|---|---|---|
| `cachyos-7.4-rc6` | `0001-bore.patch` | `CachyOS/kernel-patches@60397cf` `7.4/sched/0001-bore-cachy.patch` | **Clean after 1-hunk rebase** (stripped `#ifdef CONFIG_CACHY` context in `kernel/sched/fair.c`) |
| `cachyos-7.4-rc6` | `0002-acpi-call.patch` | `CachyOS/kernel-patches@60397cf` `7.4/misc/0001-acpi-call.patch` | **Clean** |
| `cachyos-7.4-rc6` | `0003-rt-i915.patch` | `CachyOS/kernel-patches@60397cf` `7.4/misc/0001-rt-i915.patch` | **Clean** |
| `nobara-picks` | USB pollrate, PS/Logitech wheel, `xpadneo` | Unchanged from 7.2 | **All 3 clean** |
| `post-nobara-7.2.10` | DRM async flip flag, AMD CRTC async check, SunRPC slot table 128 | Unchanged from 7.2 | **All 3 clean** |

## Bare-metal `7.4-rc6` A/B results (2026-12-10, `iommu=pt`, `DPM=auto`)

| Benchmark | `7.2.15` (`native-thinlto`, BORE=1) | `7.4-rc6` Build A (GCC, BORE=0) | **`7.4-rc6` + BORE + ThinLTO (`X86_NATIVE_CPU`)** |
|---|---:|---:|---:|
| **Radiance `8x128k` `c=1`** (`tok/s` / ITL `p50`) | `193.2` / `12.05 ms` | `193.6` / `12.00 ms` | **`194.1 tok/s`** / **`11.98 ms`** (`p99 13.30 ms`) |
| **Radiance `8x128k` `c=2`** (`tok/s` agg / slot) | `309.6` / `163.2` | `307.0` / `165.4` | **`312.6`** / **`164.8 tok/s`** |
| **Radiance `8x128k` `c=4`** (`tok/s` agg / slot) | `483.5` / `131.5` | **`495.6`** / **`134.3`** | `486.6` / `132.3 tok/s` (TTFT `50.11 ms`) |
| **Radiance `8x128k` `c=8`** (`tok/s` agg / slot) | `680.4` / `94.9` (TTFT `67.56 ms`) | `664.6` / `95.6` (TTFT `70.23 ms`) | **`686.7`** / **`98.5 tok/s`** (**TTFT `66.09 ms`**) |
| **`llama-bench` HIP (`Q6_K`, `pp512` / `tg128`)** | `2536.0` / `75.22 t/s` *(DPM=high)* | `2483.5` / `75.08 t/s` *(warm MCLK)* | **`2568.2`** / `68.87 t/s` (`+2.5%` vs `7.2.15` auto) |
| **`llama-bench` Vulkan (`Q6_K`, `pp512` / `tg128`)** | `2609.1` / `57.58 t/s` | `2605.0` / `56.29 t/s` | **`2649.0`** (`+1.7%`) / `56.59 t/s` (`+0.5%` vs BORE=0) |
| **P2P D2D / H2D Bandwidth** | `14.22` / `14.01 GB/s` | `14.22` / `14.01 GB/s` | `14.22` / `14.01 GB/s` |

Both `7.4-rc6` variants booted cleanly on `.252` with zero regressions, `kernel.sched_bore=1`, and `net2 Wake-on: g`.

## SmoothLLM inference kernel config fragment

SmoothLLM ships [`packaging/kernel/smoothllm-inference.fragment`](../packaging/kernel/smoothllm-inference.fragment) (installed to `/usr/share/smoothllm/kernel/smoothllm-inference.fragment`) for SmoothKernel `KERNEL_CONFIG_FRAGMENT=` builds targeting `aimee`, `aimee-native`, and `Smoothinfer`.

- **NPU compute drivers:** Enables `CONFIG_DRM_ACCEL=y`, `CONFIG_DRM_ACCEL_AMDXDNA=m`, and `CONFIG_DRM_ACCEL_IVPU=m`. Smoothinfer `--npu-hybrid` needs these drivers for DMA-BUF prefill on AMD XDNA and Intel NPU hosts, paired with `packaging/udev/70-smoothllm-compute.rules`.
- **Opt-in shmem and tmpfs hugepages:** Enables `CONFIG_TRANSPARENT_HUGEPAGE_SHMEM_HUGE_ADVISE=y`, `CONFIG_TRANSPARENT_HUGEPAGE_TMPFS_HUGE_ADVISE=y`, and `CONFIG_HUGETLB_PAGE_OPTIMIZE_VMEMMAP_DEFAULT_ON=y`. Shared memory callers such as PostgreSQL `shared_buffers` and `aims-db` get large pages on request without forcing system-wide compaction.
- **Locked kernel invariants:** Pins `PCI_P2PDMA`, `DMABUF_MOVE_NOTIFY`, `HSA_AMD{,_SVM,_P2P}`, `DRM_AMDGPU_USERPTR`, `SCHED_BORE`, `PREEMPT_DYNAMIC`, `HZ_1000`, `RCU_NOCB_CPU`, `IO_URING`, `BLK_WBT_MQ`, `LRU_GEN`, `TCP_CONG_BBR`, `NET_SCH_FQ`, and `NET_RX_BUSY_POLL`.

## Refreshing this snapshot

At each new RC until Linux `7.4` final ships:

1. Check `curl -s https://www.kernel.org/releases.json` and update the date and version above.
2. Re-pin `KERNEL_SOURCE_SHA256` for the new RC tarball and verify the signed tag before any release decision.
3. Re-test `patches/cachyos-7.4-rc6/`, `nobara-picks/`, and `post-nobara-7.2.10/` for zero-fuzz application.
4. When Linux `7.4` final releases, replace `cachyos-7.4-rc6` with `cachyos-7.4.0`, drop `KERNEL_SOURCE_SHA256`, qualify OpenZFS and NVIDIA DKMS plus all Smooth* flavors, and only then update `examples/smooth.env`.
