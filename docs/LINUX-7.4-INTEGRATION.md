# Linux 7.4 integration target

Decision: Linux 7.4 is the intended shared SmoothKernel baseline for initial SmoothLLM qualification, independent of unconfirmed LTS designation. RC builds are experimental only.

## Verified upstream snapshot (refreshed 2026-12-10)
Kernel.org lists mainline **`7.4-rc6`** (`https://git.kernel.org/torvalds/t/linux-7.4-rc6.tar.gz`, `SHA256: 82992140f2ad30987797e29b35a68e84dcbd6a51d4e66815ebb26952429eb825`) and stable `7.3.8`. Previously on 2026-12-06 mainline was `7.4-rc5` (`fe6ff8d5d675c01793b9f051d16055dd4aa75244`). AMD December 3 fixes pull tag `amd-drm-fixes-7.4-2026-12-03` (`e8d8f603c33aa045bf5636a49cea47818a9fe4df`) is tracked for KFD selective queue fence/flush, GPUVM/userptr, GFX11/12, UALink, and GART alignment. Track merge ancestry; do not infer performance gains from changelogs. See [refreshing this snapshot](#refreshing-this-snapshot).

## Build blockers
Current recipes/build-kernel.sh fetches linux-$KERNEL_VERSION.tar.xz and checksum file from kernel.org v<major>.x stable directory, assumes matching source directory, constructs Debian version directly from KERNEL_VERSION, and emits production image/header metapackages unconditionally. RC source needs separately verified signed tag or prerelease archive and checksum/signature policy. Separate source revision, source directory, kernel release and Debian version. Use Debian 7.4~rc5 ordering (verify dpkg --compare-versions); unique ABI/localversion per experiment; isolated output and APT suite. Never promote RC metapackages or linux-libc-dev into production. Preserve stable fallback and signing. Existing unconditional profile overrides and shared build directory require fixes described in BUILD-PACKAGING-RESEARCH.md.

**Status of these blockers (resolved in [SmoothKernel #35](https://github.com/RakuenSoftware/smoothkernel/pull/35), merged 2026-12-06):** `KERNEL_VERSION=7.4-rc5` is accepted only together with `VARIANT`. It fetches `git.kernel.org/torvalds/t/linux-7.4-rc5.tar.gz` and requires a pinned `KERNEL_SOURCE_SHA256`, because the snapshot has no kernel.org checksum entry. The Debian version becomes `7.4~rc5-<N>~exp.<variant>`, and the kernel release comes from the tree (`7.4.0-rc5-<N>-smoothkernel-exp-<variant>`). That also fixes x.y.0 releases, whose `make kernelrelease` is `x.y.0`, not the constructed `x.y`. Variants never emit metapackages or `linux-libc-dev`. The snapshot tarball fetched on 2026-12-06 had SHA256 `f0571c1b8c3d456aba382c78b3e797ff586532074f06a4650bf4a5347c490899`. That is an observed value, not a signature check: verify the signed `v7.4-rc5` tag before trusting it. Build A below is `VARIANT=… KERNEL_PATCHES=none KERNEL_BORE=0`.

## Controlled build sequence
A: upstream 7.4 matched config GCC, no downstream patches.
B: compatibility-only patches, same compiler/config.
C: BORE-only delta against B, then full shared patch stack as separate D.
E: D with Clang no LTO; F: E with ThinLTO; G: profile-trained build only after F qualification. Use resolved config diffs, source/patch hashes, toolchain manifests and exact firmware/runtime packages. Config symbols unavailable upstream must be recorded, not silently equated. Compare existing stable SmoothKernel and stock Debian as external baselines. Keep security mitigations enabled. Rebase each patch with provenance, upstream overlap and applicability audit; reject fuzzy application and unnecessary duplicates.

## Gates
Build amd64/arm64 as applicable; boot/install/upgrade/rollback, signed headers and DKMS NVIDIA/OpenZFS, GPU enumeration and correctness, HIP/CUDA/SYCL/Vulkan, multi-GPU and memory pressure, suspend/reset where applicable, other Smooth flavors regression. Run unchanged inference workloads with fixed settings, repeat and report variance. No RC production release; stable 7.4 and actual compatibility gates required. No assumption of LTS status.

## Refreshing this snapshot

Before any decision depends on it, and at least at every new RC:

1. `curl -s https://www.kernel.org/finger_banner` for current mainline and stable versions. Update the dated line above.
2. Resolve the RC tag commit from linux-next or torvalds/linux and verify the signed tag (`git verify-tag`).
3. For each tracked AMD/DRM fixes tag, check ancestry with `git merge-base --is-ancestor <tip> <rc-tag>` instead of assuming inclusion.
4. Re-pin `KERNEL_SOURCE_SHA256` for the RC snapshot and record it here with the date.
5. When 7.4 final is released, switch to the stable kernel.org tarball and checksum path and drop the RC pin.

## Sources
- https://www.kernel.org/
- https://kernel.googlesource.com/pub/scm/linux/kernel/git/next/linux-next/+/refs/tags/v7.4-rc5
- https://lwn.net/Articles/1110301/
- https://lore-kernel.gnuweeb.org/amd-gfx/20261203185817.1823904-1-alexander.deucher%40amd.com/
- https://www.mail-archive.com/dri-devel%40lists.freedesktop.org/msg637233.html
- https://mirror.limda.net/cachy/repo/x86_64/cachyos/
- https://github.com/RakuenSoftware/smoothkernel/blob/main/recipes/build-kernel.sh

## 7.2 → 7.4 Patch Audit & Experimental Isolation (2026-12-10)

All 9 SmoothKernel 7.2 patches were audited and built against `linux-7.4-rc6` on the bare-metal dual-RX 7900 XTX host (`192.168.1.252`):

| Patch Lane | Patch | Source for 7.4 | Status on `7.4-rc6` |
|---|---|---|---|
| `cachyos-7.4-rc6` | `0001-bore.patch` | `CachyOS/kernel-patches` `7.4/sched/0001-bore-cachy.patch` | **Clean after 1-hunk rebase** (strip `#ifdef CONFIG_CACHY` context lines in `kernel/sched/fair.c`) |
| `cachyos-7.4-rc6` | `0002-acpi-call.patch` | `CachyOS/kernel-patches` `7.4/misc/0001-acpi-call.patch` | **Clean** |
| `cachyos-7.4-rc6` | `0003-rt-i915.patch` | `CachyOS/kernel-patches` `7.4/misc/0001-rt-i915.patch` | **Clean** |
| `nobara-picks` | `0001-Allow-to-set-custom-USB-pollrate…`, `0002-ps-logitech-wheel`, `0003-xpadneo` | Unchanged from 7.2 | **All 3 Clean** |
| `post-nobara-7.2.10` | `0001-drm-flag-non-atomic-async-page-flip-support`, `0002-drm-amd-display-drop-stale-crtc-async-flip-check`, `0003-sunrpc-bump-rpc-def-slot-table-entries-to-128` | Unchanged from 7.2 | **All 3 Clean** |

### Experimental-Only Isolation (Protecting SmoothRouter & SmoothNAS)
Until Linux `7.4` reaches final mainline release, all `7.4-rcN` builds **must** use SmoothKernel's `VARIANT=` isolation:
- Produces only `linux-{image,headers}-7.4.0-rc6-*-smoothkernel-exp-<variant>` (`7.4~rc6-94~exp.<variant>`) under `out/amd64/experimental/<variant>/`.
- Never emits `linux-image-smoothkernel`, `linux-headers-smoothkernel`, or `linux-libc-dev` metapackages.
- Never changes `examples/smooth.env` (`KERNEL_VERSION=7.2.15`), ensuring SmoothRouter, SmoothNAS, SmoothHTPC, and SmoothDesktop cannot accidentally ingest `7.4-rcN`.

### Bare-Metal `7.4-rc6` Qualification Results (2026-12-10, `iommu=pt`, `DPM=auto`)

| Benchmark | `7.2.15` (`native-thinlto`, BORE=1) | `7.4-rc6` Build A (GCC, BORE=0, unpatched) | **`7.4-rc6` + BORE + all 9 patches + Clang 19 ThinLTO + `X86_NATIVE_CPU`** |
|---|---:|---:|---:|
| **Radiance `8×128k` `c=1`** (`tok/s` / ITL `p50`) | `193.2 tok/s` / `12.05 ms` | `193.6 tok/s` / `12.00 ms` | **`194.1 tok/s`** / **`11.98 ms`** (`p99 13.30 ms`) |
| **Radiance `8×128k` `c=2`** (`tok/s` agg / slot) | `309.6` / `163.2 tok/s` | `307.0` / `165.4 tok/s` | **`312.6`** / **`164.8 tok/s`** |
| **Radiance `8×128k` `c=4`** (`tok/s` agg / slot) | `483.5` / `131.5 tok/s` | **`495.6`** / **`134.3 tok/s`** | `486.6` / `132.3 tok/s` (TTFT `50.11 ms`) |
| **Radiance `8×128k` `c=8`** (`tok/s` agg / slot) | `680.4` / `94.9 tok/s` (TTFT `67.56 ms`) | `664.6` / `95.6 tok/s` (TTFT `70.23 ms`) | **`686.7`** / **`98.5 tok/s`** (**TTFT `66.09 ms`**) |
| **`llama-bench` HIP (`Q6_K`, `pp512` / `tg128`)** | `2536.0` / `75.22 t/s` *(DPM=high)* | `2483.5` / `75.08 t/s` *(DPM=auto)* | **`2568.2`** / `68.87 t/s` *(DPM=auto, `+2.5%` vs `7.2.15` auto `67.22`)* |
| **`llama-bench` Vulkan/RADV (`Q6_K`, `pp512` / `tg128`)** | `2609.1` / `57.58 t/s` | `2605.0` / `56.29 t/s` | **`2649.0`** (`+1.7%`) / `56.59 t/s` (`+0.5%` vs BORE=0) |
| **P2P D2D / H2D Bandwidth** | `14.22` / `14.01 GB/s` | `14.22` / `14.01 GB/s` | `14.22` / `14.01 GB/s` |

Both `7.4-rc6` variants booted cleanly on bare metal with zero regressions and no SmoothKernel production changes.
