# Build and packaging investigation

Status: source audit and vendor documentation review; no dependency solver runs. SmoothKernel findings were re-checked on 2026-12-06 against SmoothKernel `89ad633`; corrections and the proposed fix are noted inline.

## SmoothKernel build audit
Source: recipes/build-kernel.sh in SmoothKernel. CONFIG_SOURCE and LOCALVERSION are configurable, but apply_smoothkernel_profile forces SCHED_BORE, PREEMPT and HZ_1000 after seeding. A config seed alone cannot create a scheduler control. The script also emits production image/header metapackages unconditionally, shares a build directory keyed by version/architecture, and generates linux-libc-dev with a non-variant package version. (Correction: an earlier version of this document said BUILD_NUMBER overrides were ignored. They are not. `recipes/build-number.sh` honours `BUILD_NUMBER` from the environment, and release CI depends on that.) The final make invocation removes MAKEFLAGS, so compiler settings must be passed through the shared make arguments used by both configuration and build, not through MAKEFLAGS. A tree whose BORE patch lane is missing or misnamed was configured without error, because `olddefconfig` silently drops `SCHED_BORE`. STRIP_DEBUG_INFO=0 merely skips stripping; it does not enable BTF by itself. Existing signing, DKMS header postinst and host-tool dependency checks are useful; release key availability and actual boot remain unverified.

Propose explicit experimental variant, isolated build/output directory, compiler selection (LLVM=1 where applicable), post-profile config fragment and resolved config assertions. Suppress production metapackages and boot hooks, avoid publishing experimental linux-libc-dev, give packages unique release/version identity and keep them in a separate APT suite. Preserve production defaults. Test GCC baseline, Clang non-LTO, ThinLTO, BORE control, HZ and preemption independently. Validate headers and actual DKMS compilation/load for NVIDIA and ZFS; do not assume Clang/LTO compatibility.

**Fix ([SmoothKernel #35](https://github.com/RakuenSoftware/smoothkernel/pull/35), merged 2026-12-06).** `VARIANT=<name>` produces release `<ver>-<N>-smoothkernel-exp-<name>` and version `<ver>-<N>~exp.<name>`, which sorts below production. It uses its own build and output directories, emits no `linux-libc-dev` and no metapackages, and writes a build manifest (source, patch, fragment, resolved-config and compiler hashes). Knobs: `KERNEL_BORE`, `KERNEL_HZ`, `KERNEL_PREEMPT`, `KERNEL_CC` (gcc/clang via `LLVM=1` in the shared make arguments), `KERNEL_LTO`, `KERNEL_PATCHES=none` and `KERNEL_CONFIG_FRAGMENT`. Every build, production included, now asserts the resolved BORE/HZ/preemption/compiler/LTO settings and every fragment line, so a missing BORE lane fails the build. Without `VARIANT`, all knobs are refused. Configuration-stage runs passed for production, bore-off/HZ 250/lazy, Clang ThinLTO, pristine upstream plus fragment, and 7.4-rc5. Bad fragments and a misnamed lane failed as intended. Release CI then built and packaged the production path in full on amd64 and arm64, including ZFS DKMS and header-ordering checks. A full *variant* package build (CI never sets `VARIANT`) and a boot remain outstanding.

## Native GPU packaging candidates
AMD's current ROCm (10.x, built with TheRock) ships a native Debian 13 repository at `stable.repo.amd.com/rocm/core/packages/debian13/`; the legacy `repo.radeon.com/rocm/apt/` stream ended at 7.2.4 (Ubuntu only). See [GPU-COMPATIBILITY](GPU-COMPATIBILITY.md#tracking-current-mesa-firmware-and-rocm). Do not mix generations. Avoid wildcard high-priority vendor pinning and external AMDGPU DKMS unless explicitly qualified. NVIDIA CUDA guide lists Debian13; use versioned toolkit/runtime packages separately from matched driver packages. Intel NEO upstream releases provide matched GMM/IGC/Level Zero GPU debs and checksums; Debian package search shows modern intel-compute-runtime in testing/unstable but not Trixie. Prefer a coherent backport to importing unstable binaries or Ubuntu PPAs. Intel oneAPI toolkit repo is separate from GPU driver stack. Keep shared Mesa/firmware ownership intact.

## Dependency closure protocol
Use clean Trixie amd64 chroots with signed, pinned repository snapshots. Record apt-cache policy and apt-get -s install output for each vendor runtime and combined installation. Reject unexpected base package replacement, removal, foreign distro upgrades or external kernel driver installation. Inspect dpkg-deb metadata, ELF NEEDED/SONAME, symbol versions, loader paths, firmware and licenses. Install in disposable chroot, run loader checks; physical boot and compute tests remain mandatory. Split runtime and development metapackages; preserve ordinary upstream app installation. Test llama.cpp native builds and vLLM upstream wheels/containers separately; Python wheels may bundle libraries, so OS library variants do not necessarily affect them. Radiance upstream identity still needs confirmation. No application orchestration.

## Index-level ROCm closure for gfx1100 (2026-12-06)

Computed from the Trixie and trixie-backports `Packages`/`Contents` indexes (first alternative of each dependency, Depends and Pre-Depends only). No apt solver, chroot or hardware was involved, so this is the starting point for the protocol above, not a substitute for it.

- **Debian's own stack resolves completely.** Roots `hipcc libamdhip64-dev librocblas-dev libhipblas-dev librocsolver-dev librccl-dev rocminfo rocm-smi` close over 150 packages with nothing unresolved, all from Trixie main.
- **Its versions are mixed, as Debian builds them:** HIP 5.7.1 (`rocm-hipamd` 5.7.1-6+deb13u1), rocBLAS/hipBLAS/rocSOLVER 5.5.1, RCCL 5.4.3, ROCr 6.1.2, hsakmt 6.2.4, comgr and device-libs 6.0, all on LLVM/Clang 17. That is roughly ROCm 5.5–6.1, two or more major releases behind AMD's current 7.2.x.
- **gfx1100 has native kernels.** `librocblas0` (rocBLAS 2.47.0) ships Tensile code objects for gfx803, gfx900, gfx906, gfx908, gfx90a, gfx1010, gfx1030 and gfx1100–gfx1102. The RX 7900 XTX is covered without `HSA_OVERRIDE_GFX_VERSION`.
- **A Debian-native llama.cpp path exists.** trixie-backports carries `libggml0-backend-hip` 0.27.0-1~bpo13+1, linked against Debian's `libamdhip64-5`, `libhipblas0` and `librocblas0`, alongside Vulkan, BLAS and RPC backends. That gives an all-Debian HIP/Vulkan llama.cpp baseline for milestone 0.1 with no vendor repository.
- **AMD's legacy repository has no Debian 13 dist, but the current one does.** `repo.radeon.com/rocm/apt/` (legacy stream, last release 7.2.4) lists only `jammy` and `noble`. AMD's current ROCm 10.x stream is published separately at `stable.repo.amd.com/rocm/core/packages/` with `debian12` and `debian13` alongside Ubuntu, RHEL and SLES. It was missed in the first pass of this research.

**apt solver confirmation (2026-12-06).** `apt-get -s install --no-install-recommends` was run against trixie, trixie-updates and trixie-backports using a throwaway apt state and an empty dpkg status, so it simulated a clean system on the reference host without touching its packages. It agreed with the index result: the ROCm roots install 150 packages with no errors or conflicts, and `-t trixie-backports libggml0-backend-hip libggml0-backend-vulkan` installs 33. The versions match the list above. A chroot install and physical compute remain outstanding.

## Physical smoke test on the reference workstation (2026-12-06)

This ran in a disposable unprivileged LXC on the reference host (Proxmox kernel 7.0.14-pve, in-tree amdgpu/KFD), using Debian Trixie packages and one RX 7900 XTX. A llama.cpp service already had about 91% of each card's VRAM allocated, so only tiny models fit. These are compatibility results, not benchmarks: the host was not idle.

| Check | Result |
|---|---|
| `rocminfo` (ROCr 6.1.2) | Both 7900 XTX enumerate as gfx1100, but only once **every** GPU render node is passed into the container. With one render node, ROCr fails at startup with `HSA_STATUS_ERROR_OUT_OF_RESOURCES`, because the KFD topology still lists both GPUs |
| HIP 5.7.1 vector add (1M floats) | 0 mismatches |
| rocBLAS 5.5.1 SGEMM 512×512 | Success; matches a CPU reference |
| Upstream llama.cpp `527b671` with `GGML_HIP` | **Refused at configure time: "At least ROCM/HIP V6.3 is required".** It also needed two Debian-specific workarounds first: CMake 3.31 does not search the multiarch `hip-lang` path, and clang-17 needs an explicit `--rocm-device-lib-path` |
| Matched Debian llama.cpp + HIP | None for Trixie. sid's `llama.cpp` 1.1.1 needs `libggml1 >= 1.2`. The backports `libggml1` has no HIP backend, and only the older `libggml0` 0.27.0 has one |
| Upstream llama.cpp `527b671` with `GGML_VULKAN` (Mesa RADV 25.0.7, Vulkan 1.4.305) | Builds and runs. Qwen2.5-0.5B-Instruct Q4_K_M (SHA256 `74a4da8c…a9db`): pp512 ≈ 27,000 t/s, tg128 ≈ 596 t/s on one card. Greedy output ("The capital of France is Paris.") identical across 3 runs |

**Debian's own ROCm.** It is a working *runtime* on gfx1100: it enumerates, computes and runs BLAS correctly. But it is too old for current llama.cpp's HIP backend (HIP 6.3 or newer required) and has no matched Debian llama.cpp HIP build. It is a fallback only.

### AMD ROCm 10.2 and Mesa 26.1 (2026-12-06)

The same host, kernel and conditions in a second disposable LXC, using AMD's native Debian 13 repository (`stable.repo.amd.com/rocm/core/packages/debian13`, suite `stable`, dated 2026-11-12, offering 10.0, 10.1 and 10.2) and llama.cpp `527b671`:

| Check | Result |
|---|---|
| `apt install amdrocm10.2-gfx1100` | 30 packages, native Debian 13 builds, installed to `/opt/rocm` (`core-10.2`). Runtime only; headers and `hipcc` come from `amdrocm-core-sdk10.2-gfx1100` |
| `rocminfo` (ROCr 1.21) | Both 7900 XTX as gfx1100 on the in-tree 7.0.14-pve amdgpu/KFD; no `amdgpu-dkms` |
| HIP 7.17 vector add / rocBLAS SGEMM 512×512 | 0 mismatches / matches the CPU reference |
| llama.cpp `GGML_HIP` (AMD clang 24) | Configures and builds with **no workarounds** |
| llama.cpp HIP, Qwen2.5-0.5B Q4_K_M | Correct, identical greedy output ×3; pp512 ≈ 27,000 t/s (±11,000 on the busy host), tg128 ≈ 442 t/s |
| llama.cpp Vulkan, Mesa 25.0.7 → 26.1.6 (backports), same container | pp512 27,730 → 27,927 t/s; tg128 599 → 608 t/s (±10). Within noise for this model; output correct on 26.1.6 |

**Conclusion for 0.1.** Both accelerator paths work on stock Trixie plus vendor and backports packages, with no rebuilds:

1. **HIP:** AMD ROCm 10.x from AMD's Debian 13 repository, per-architecture packages (`-gfx1100`), pinned to one exact minor release.
2. **Vulkan:** Mesa 26.1 from trixie-backports. Newer Mesa is a compatibility and feature requirement; this tiny-model test shows no speed difference.

The tiny model and busy host make these compatibility results only. HIP vs Vulkan throughput must be measured on an idle host with realistic models before any default is chosen.

Container note for GPU CI runners: pass all render nodes plus `/dev/kfd` (and `lxc.prlimit.memlock: unlimited`), or ROCr fails at startup.

### NVIDIA CUDA 13.5 on the RTX 5080 (2026-12-06)

The reference host's RTX 5080 (GB203, sm_120) runs NVIDIA's **open kernel module 615.71.09** from NVIDIA's `debian13` CUDA repository (`cuda-keyring`, `firmware-nvidia-gsp`, module built on the host). Another container already shares the card (6.5 of 16 GB in use). The test used a disposable unprivileged LXC with `/dev/nvidia{0,ctl,-uvm,-uvm-tools}`, cgroup device majors 195 and 506, and the host's 615.71.09 userspace driver libraries (`libcuda`, `libnvidia-ml`, `-ptxjitcompiler`, `-nvvm`, `-gpucomp`, `nvidia-smi`) bind-mounted read-only. The toolkit came from the same repository inside the container.

Newest available as of this date: **CUDA 13.5** (`cuda-toolkit-13-5` 13.5.0-1) and driver **620.70.10** (`nvidia-open`). The host driver was not upgraded, because that needs the module reloaded under a running container.

| Check | Result |
|---|---|
| `cuda-toolkit-13-5` install | 128 packages, no driver or kernel packages pulled in; nvcc V13.5.37 |
| Runtime vs driver | Runtime 13.5 on a driver reporting CUDA 13.4 (`13040`): minor-version compatibility works for this workload |
| CUDA vector add (1M) / cuBLAS SGEMM 512×512 (pedantic math), `sm_120` | 0 mismatches / matches the CPU reference |
| llama.cpp `527b671`, `GGML_CUDA`, `CMAKE_CUDA_ARCHITECTURES=120` | Configures and builds with no workarounds |
| llama.cpp CUDA, Qwen2.5-0.5B Q4_K_M | Correct, identical greedy output ×3; pp512 ≈ 59,600 t/s, tg128 ≈ 893 t/s while sharing the card |

**Packaging implications.** The driver (kernel module plus matching userspace) belongs to the host and the kernel. The toolkit and runtime are separable and can run ahead of the driver within a CUDA major version. On SmoothLLM:
- `nvidia-open` DKMS builds against SmoothKernel headers and is signed through the shared Secure Boot path. This is untested: the host runs the Proxmox kernel, not SmoothKernel.
- The driver branch is pinned and qualified like ROCm. NVIDIA's repository also ships `dkms` and `dh-dkms`, newer than Debian's, which would take over all DKMS builds (ZFS included): `smoothllm-cuda-repo` keeps Debian's ([CHANNELS](CHANNELS.md)).
- `cuda-toolkit-13-N` is installed per application need, never via the unversioned `cuda` metapackage, which also pulls the driver.

## SmoothKernel boot validation in a VM (2026-12-06)

A disposable UEFI VM on the reference host (q35, OVMF without enrolled keys, 16 vCPU, 32 GB, Debian 13.8 `genericcloud` image verified against Debian's SHA512SUMS, no GPU passthrough because the host's GPUs are in use) tested what a VM can test: packaging, boot, configuration, DKMS and rollback. It did not test GPU compute or performance.

| Check | Result |
|---|---|
| Baseline | Stock `6.12.118+deb13-cloud-amd64` boots |
| `linux-image-smoothkernel` + `linux-headers-smoothkernel` from smoothapt `common` | 7.2.15-87 installs; GRUB's default moves to it |
| Production SmoothKernel boot | Boots; `sched_bore` sysctls present, `CONFIG_SCHED_BORE=y`, HZ 1000, preempt `(full) lazy` |
| `openzfs-zfs-dkms` 2.4.4-87 | Builds and loads (`zfs-kmod-2.4.4-87`) |
| `nvidia-kernel-open-dkms` 620.70.10 (NVIDIA's newest, `debian13` repo) | Builds against SmoothKernel headers (`nvidia`, `-uvm`, `-modeset`, `-drm`, `-peermem`); module load reports "No NVIDIA GPU found", as expected without a GPU |
| bore-off variant (7.2.15-89 `~exp.bore.off`, local build) | Installs alongside production; DKMS automatically builds ZFS and NVIDIA for it |
| GRUB default with the variant installed | Stays on production; boots the variant only through `grub-reboot` |
| bore-off variant one-time boot | Boots; no `sched_bore`, `# CONFIG_SCHED_BORE is not set`, HZ 1000, full preemption, ZFS loads |
| Next normal reboot | Back on production |
| Purge variant | Image, modules, both DKMS trees and GRUB entries removed |
| llama.cpp `527b671` CPU, Qwen2.5-0.5B Q4_K_M | Correct, identical greedy output ×3 |

**Findings.**

1. **No BTF, and therefore no sched_ext.** SmoothKernel builds with `STRIP_DEBUG_INFO=1`. BTF is generated from DWARF at build time, so `CONFIG_DEBUG_INFO_BTF` goes off with it; stock Debian keeps it. Inference does not need BTF (every test above ran without it). What is lost:
   - `CONFIG_SCHED_CLASS_EXT` depends on BTF and is silently absent from SmoothKernel's configs, so loadable eBPF schedulers (`scx_lavd`, `scx_bpfland` and similar) cannot run.
   - CO-RE eBPF tracing (bpftrace, libbpf-tools such as `runqlat` and `offcputime`) cannot run, which limits explaining kernel-tuning results. `perf` still works.
   - systemd logs `bpf-restrict-fs: Failed to load BPF object` and `Unable to load sysctl monitor BPF program`, and units that set `RestrictFileSystems=` run unrestricted. Which units are affected has not been checked.

   Not a 0.1 requirement. Decide it with the 0.3 scheduler experiments. If sched_ext or eBPF diagnosis is wanted, SmoothKernel needs to keep BTF while still not shipping DWARF or a debug package: build with DWARF, strip it from installed objects, and keep `.BTF`. That costs about 5–10 MB of image size and slower builds.
2. **Variants stayed off the default boot only through package naming.** `boot-newest` enumerated `linux-image-*-smoothkernel`, which `…-smoothkernel-exp-<variant>` does not match. If it had matched, `dpkg` would have ranked `7.2.15-89~exp.bore.off` above production `7.2.15-87`. Fixed in [SmoothKernel #36](https://github.com/RakuenSoftware/smoothkernel/pull/36), which skips `-exp-` releases explicitly.
3. **Secure Boot is not testable yet.** The production image has no signature table (`sbverify`): the `RAKUEN_SECUREBOOT_SIGNING_*` release secrets are not provisioned. Packaged modules carry only the build-time autogenerated key, and `smooth-secureboot` is not published in any smoothapt suite. Per SmoothKernel's `docs/signing.md`, such an image does not boot under shim.
4. **The watchdog message is not a regression.** SmoothKernel boots log `watchdog did not stop!` at reboot. That is systemd's reboot watchdog on `iTCO_wdt`, a driver Debian's cloud kernel lacks.

## SmoothLLM packaging & tooling validation in a Debian Trixie VM (2026-12-08)

A disposable UEFI VM on the reference host (q35, OVMF, 4 vCPU, 8 GB RAM, Debian 13 `genericcloud` amd64 image verified against Debian's `SHA512SUMS`, no GPU passthrough) tested SmoothLLM's Debian packaging, APT closure script, systemd service, TuneD profiles, and CLI/API tooling end-to-end before being destroyed.

| Check | Result |
|---|---|
| `dpkg-buildpackage -us -uc -b` on Debian 13 (Python 3.13) | Built `smoothllm-tools`, `smoothllm-tuned-profiles`, and `smoothllm-apt-config` cleanly; all 51 unit/integration tests passed during `dh_auto_test` |
| `apt-get install` of all 3 `.deb` packages | Clean install; `smoothllm-admin.service` enabled and active under systemd (`NoNewPrivileges=yes`, `ProtectSystem=strict`) |
| `scripts/verify-apt-closure.sh` (Trixie + `trixie-backports` + AMD ROCm 10.2 `debian13`) | Forbidden packages (`amdrocm`, `amdrocm-core-sdk`, `libamdhip64-5`) pinned to `(none)`. `mesa-vulkan-drivers` `26.1.6-1~bpo13+1` and `firmware-amd-graphics` `20260916-1~bpo13+1` selected. Simulated installs: Vulkan+firmware (40 pkgs), ROCm 10.2 `gfx1100` runtime (83 pkgs), combined Vulkan+ROCm 10.2 runtime & SDK (137 pkgs) — 0 conflicts, 0 removals, 0 forbidden packages |
| Live `apt-get install mesa-vulkan-drivers firmware-amd-graphics` under `smoothllm-apt-config` | Installed `26.1.6-1~bpo13+1` and `20260916-1~bpo13+1` cleanly from `trixie-backports` |
| `smoothllm-admin` HTTP API (`127.0.0.1:8420`) | `/api/v1/health`, `/api/v1/tuples`, `/api/v1/profiles` responded `200 OK` |
| `smoothllm-diag profile select` (live `tuned-adm`) | Switched `virtual-guest` → `smoothllm-general` → `smoothllm-performance` → `smoothllm-general` cleanly |
| `smoothllm-diag inspect`, `topology`, `recommend`, `abi`, `abi --pid`, `rollback record/plan` | All passed; `rollback plan` generated exact `grub-reboot` and `grub-set-default` commands |
| `smoothllm-diag gate /usr/share/smoothllm/tuples/0.1-cpu-vulkan.json` | 9/10 checks passed (`os.release`, `kernel.variant`, `packages.forbidden`, `vulkan.mesa`, `vulkan.firmware`, `guardrails.loader`, `guardrails.kernel_cmdline`, `topology.pcie_link`, `rollback.ready`); only `kernel.release` failed as expected on stock `6.12.118+deb13-cloud-amd64` |
| SmoothKernel `7.2.15-87-smoothkernel` boot from `updates.rakuensoftware.com/public` (`common` suite) in second disposable VM (`9902`) | Booted `7.2.15-87-smoothkernel` (`sched_bore=1`), `smoothllm-diag apt status` reported `HEALTHY`, `smoothllm-diag gate /usr/share/smoothllm/tuples/0.1-cpu-vulkan.json` and `GET /api/v1/tuples/smoothllm-0.1-cpu-vulkan-candidate/gate` passed **11/11** (`warn=0, fail=0`), `rollback record` persisted `verified=True`, `rollback plan` generated exact `grub-reboot`/`grub-set-default` commands to `6.12.121+deb13-cloud-amd64`, and `smoothllm-bench load-time` ran cleanly |
| Idle auto-sleep & wake-on-demand in third disposable VM (`9903`, `debian-13-generic`, `e1000e`, ACPI S3 enabled) | `smoothllm-power status` detected `mem` / `deep` S3 support and confirmed WoL guardrail safely blocks auto-sleep when NIC lacks hardware WoL (QEMU `e1000e` reports `supports=d`). With `idle_timeout_s=10`, `smoothllm-sleepd.service` automatically suspended VM `9903` into ACPI S3 (`VM status: paused (suspended)`). `smoothllm-wake proxy` sent 3 WoL MagicPackets + QEMU `system_wakeup`, held the incoming HTTP request across S3 resume, and returned `HTTP 200` from the awakened VM in **4.33 s** |

## Bare-metal SmoothLLM validation on the reference workstation (2026-12-10)

Installed SmoothLLM `v0.2.14-7967863` (built via shared `smoothiso`, booting SmoothKernel `7.2.15-87-smoothkernel`) bare-metal on the reference workstation: Threadripper 3970X (32C/64T, NPS1), 8×32 GB (256 GB) quad-channel DDR4-3600, Intel Optane 905P (`894 GB`), and 2× AMD RX 7900 XTX (`gfx1100`, both PCIe Gen4 x16, 32 GB ReBAR, 49,120 MiB VRAM).

| Check / Measurement | Result |
|---|---|
| RAM bandwidth (AVX2 4-way read-only, 1 GiB >> 128 MiB L3, `smoothllm-performance`) | **83.47 GB/s** (8T), 83.12 GB/s (16T), 82.48 GB/s (32T) vs ~70 GB/s in LXC (+19%) |
| STREAM (3 GiB working set, `balanced` → `smoothllm-performance`) | Copy 57.47 → **58.32 GB/s**; Triad 61.08 → **63.17 GB/s**; Scalar Read **80.28 GB/s** |
| ROCm 10.2 (`amdrocm10.2-gfx1100` + `amdrocm-core-sdk10.2-gfx1100`) + `llama.cpp` `758aae5` (HIP, `amdclang++`, `gfx1100`) | Built cleanly; both RX 7900 XTXs enumerated via `/dev/kfd` |
| `Qwen4-35B-A3B-Unbound Q8_0` (35.6 GiB GPU + 20.2 GiB `per_layer_token_embd.weight=CPU`, `--load-mode none`, `-fa 1`): `-sm layer`, `DPM=auto` | `pp512`: 2,999.7 tok/s, `pp2048`: 4,264.9 tok/s, `tg128`: **46.87 tok/s** |
| Same model, `-sm layer`, **`DPM=high`** (`power_dpm_force_performance_level=high`) | `pp512`: 2,919.0 tok/s, `tg128`: **71.83 tok/s (+53%)** |
| Same model, **`-sm tensor`** (no MTP, P2P disabled in kernel) | `pp512`: 3,618.8 tok/s, `tg128`: **72.03 tok/s** |
| `llama-server` 3×128k (`-c 393216 -np 3`, `-sm tensor`, `q4_0` KV) + **MTP (`draft-n-max=3`)** | **107.02 tok/s** prose (72% acc.), **86.86 tok/s** C11 code (50% acc.), **91.26 tok/s** aggregate across 3 concurrent slots |
| Multi-GPU P2P audit (`/boot/config-7.2.15-87-smoothkernel` + `hipDeviceCanAccessPeer`) | `# CONFIG_PCI_P2PDMA is not set` compiled out `CONFIG_HSA_AMD_P2P` (`p2p_links/` empty, `Peer 0 -> 1: 0`). Fixed in SmoothKernel #37 (`CONFIG_PCI_P2PDMA=y`, `CONFIG_DMABUF_MOVE_NOTIFY=y`, `CONFIG_HSA_AMD_P2P=y`) |
| GPU DPM audit (`amd-smi` during `tg256` under `DPM=auto`) | GPU 0 sat at 38 W with `MEM_0=456 MHz` (max 1249 MHz) and `FCLK_0=601 MHz` (max 2301 MHz). Added reversible AMD GPU DPM `high`/`COMPUTE` hook to `smoothllm-performance` TuneD profile |

## References
- https://github.com/RakuenSoftware/smoothkernel/blob/main/recipes/build-kernel.sh
- https://rocm.docs.amd.com/projects/install-on-linux/en/develop/install/install-methods/package-manager/package-manager-debian.html
- https://rocmdocs.amd.com/en/latest/install/rocm.html
- https://docs.nvidia.com/cuda/cuda-installation-guide-linux/
- https://github.com/intel/compute-runtime/releases
- https://packages.debian.org/search?keywords=intel-compute-runtime&searchon=sourcenames
- https://packages.debian.org/sid/source/intel-compute-runtime
- https://packages.debian.org/trixie/librocblas0
- https://packages.debian.org/trixie-backports/libggml0-backend-hip
- https://repo.radeon.com/rocm/apt/
- https://developer.download.nvidia.com/compute/cuda/repos/debian13/x86_64/
- https://docs.nvidia.com/cuda/cuda-toolkit-release-notes/index.html
- https://docs.nvidia.com/deploy/cuda-compatibility/
