# Linux 7.4 integration and experimental isolation

Linux `7.4` is the next intended shared SmoothKernel baseline once it reaches final mainline release. Until then, every `7.4-rcN` build stays strictly isolated under SmoothKernel's `VARIANT=` system so SmoothRouter, SmoothNAS, SmoothHTPC, and SmoothDesktop never ingest release-candidate kernels.

```mermaid
flowchart LR
    Src["linux-7.4-rc6.tar.gz (Pinned SHA256)"] --> A["Build A: rc6-upstream (GCC, BORE=0, unpatched)"]
    A --> D["Build D/F: rc6-bore-thinlto (Clang 19, ThinLTO, X86_NATIVE_CPU, BORE=1, all 9 patches)"]
    D --> Exp["out/amd64/experimental/ (No metapackages, No linux-libc-dev)"]
    Exp -. "Safe one-shot grub-reboot on .252" .-> Test["Bare-Metal A/B vs 7.2.15"]
    Prod["Production examples/smooth.env (7.2.15)"] --> Flavors["SmoothNAS / SmoothRouter / SmoothHTPC (Untouched)"]
```

## Upstream snapshot (refreshed 2026-12-10)

- **Mainline:** Linux **`7.4-rc6`** (`https://git.kernel.org/torvalds/t/linux-7.4-rc6.tar.gz`, `SHA256: 82992140f2ad30987797e29b35a68e84dcbd6a51d4e66815ebb26952429eb825`).
- **Stable:** Linux `7.3.8` (`https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-7.3.8.tar.xz`).
- **SmoothKernel RC support:** Merged in [SmoothKernel #35](https://github.com/RakuenSoftware/smoothkernel/pull/35). `recipes/build-kernel.sh` refuses `-rc` versions unless both `VARIANT` and `KERNEL_SOURCE_SHA256` are set, constructs Debian version `7.4~rc6-<N>~exp.<variant>`, and never emits `linux-image-smoothkernel`, `linux-headers-smoothkernel`, or `linux-libc-dev`.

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

## Refreshing this snapshot

At each new RC until Linux `7.4` final ships:

1. Check `curl -s https://www.kernel.org/releases.json` and update the date and version above.
2. Re-pin `KERNEL_SOURCE_SHA256` for the new RC tarball and verify the signed tag before any release decision.
3. Re-test `patches/cachyos-7.4-rc6/`, `nobara-picks/`, and `post-nobara-7.2.10/` for zero-fuzz application.
4. When Linux `7.4` final releases, replace `cachyos-7.4-rc6` with `cachyos-7.4.0`, drop `KERNEL_SOURCE_SHA256`, qualify OpenZFS and NVIDIA DKMS plus all Smooth* flavors, and only then update `examples/smooth.env`.
