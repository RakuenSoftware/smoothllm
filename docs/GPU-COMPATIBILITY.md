# GPU compatibility and native compute runtimes

Vendor support matrices and SmoothLLM qualification are separate facts. A GPU enters the `qualified` tier only after passing bare-metal SmoothKernel boot, ABI audit, 3-repeat greedy determinism, and sustained thermal load ([SCOPE.md](SCOPE.md#support-tiers)).

## AMD: Default ROCm/TheRock (MI50 `gfx906` + multi-arch) and legacy `0.1-gfx1100` ROCm 10.2

SmoothLLM uses SmoothKernel's in-tree `amdgpu` and `amdkfd` drivers rather than external `amdgpu-dkms` packages. `70-smoothllm-compute.rules` exposes `/dev/kfd` and `/dev/dri/renderD*` to the `render` group with least privilege.

- **Default ROCm stack (`tuples/0.5-amd-therock.json`, `packaging/backends/therock.json`):** SmoothLLM natively builds and ships `ROCm/TheRock` as its default ROCm runtime under `/opt/smoothllm/therock` via a unified base package (`smoothllm-rocm-therock`) plus per-architecture target packages (`smoothllm-rocm-therock-gfx906` for Instinct MI50 / Vega 20, `gfx1100`, `gfx1201`, `gfx1151`, `gfx1030`, `gfx90a`, and `gfx942`). Units opt into `/opt/smoothllm/therock` via unit-scoped `ROCM_PATH` / `LD_LIBRARY_PATH` or `RPATH`, never touching `/opt/rocm` or `/etc/ld.so.conf.d/`, and never spoofing `HSA_OVERRIDE_GFX_VERSION`.
- **Legacy qualified stack (`tuples/0.1-gfx1100.json`, `.252`, dual RX 7900 XTX `gfx1100`):** `7.2.15-93-smoothkernel`, `amdrocm10.2-gfx1100` (`10.2.0-2` from AMD's native Debian 13 repository), `mesa-vulkan-drivers` (`26.1.6-1~bpo13+1`), and `firmware-amd-graphics` (`20260916-1~bpo13+1`). Passed `18/18` gate checks, 3-repeat determinism on HIP and Vulkan/RADV, and upstream `vLLM 0.35.0` (`tp=2`) ([BENCHMARK-RESULTS-0.1.md](BENCHMARK-RESULTS-0.1.md)). Retained as an optional compatibility lane.
- **No ROCm generation mixing:** Debian 13's stock ROCm `5.7`/`6.1`, legacy AMD ROCm `10.2` (`/opt/rocm/core-10.2`), and SmoothLLM TheRock (`/opt/smoothllm/therock`) must never sit on the same load path. `smoothllm-diag abi` enforces this.
- **DPM nuance on `gfx1100`:** `smoothllm-performance` selects `5 COMPUTE` with `DPM=auto`, preserving dynamic SCLK boost on lockstep `tp=2` Radiance (**680.4 tok/s** at `c=8`, `+8.4%` over `DPM=high`).

## NVIDIA: `0.3-rtx5080-cuda` LXC-verified on CUDA 13.5 and driver 620

Blackwell (`sm_120`, RTX 5080) requires NVIDIA's open kernel modules (`nvidia-kernel-open-dkms`). Closed proprietary kernel modules (`nvidia-kernel-dkms`) and unversioned `cuda` / `cuda-drivers` metapackages are blocked at `Pin-Priority: -1` in `packaging/apt/91-smoothllm-nvidia-pins.pref`.

- **LXC verification (`.253`, 2026-12-10):** Host driver `620.70.10` with `cuda-nvcc-13-5` (`13.5.79`) built and ran `llama.cpp` (`sm_120`) at **935.51 ± 2.56 t/s** `tg128`, `0` missing DSOs, and 3/3 greedy determinism matching Intel UHD 770 bit-for-bit. `nvidia-kernel-open-dkms` `620.70.10` also built against SmoothKernel `7.2.15-87` in a VM.
- **Remaining gate for promotion:** Bare-metal SmoothKernel boot with signed Secure Boot `nvidia-kernel-open-dkms`.

## Intel: `0.4-intel-sycl-vulkan` LXC-verified on Mesa 26.1.6 ANV

SmoothKernel enables in-tree `i915` and `xe` drivers (`Xe GPUSVM`, `PAGEMAP`, Intel IOMMU/SVM) as modules. `INTEL_VPU` (NPU) is not yet enabled in the canonical config and awaits dedicated qualification.

- **LXC verification (`.253`, 2026-12-10):** Intel UHD Graphics 770 (RPL-S `0x8086:0xa780`) with `mesa-vulkan-drivers` `26.1.6-1~bpo13+1` (ANV Vulkan `1.4.354`) ran `llama.cpp` at **788.93 ± 0.80 t/s** `pp512` and **37.77 ± 0.11 t/s** `tg128`, with `0` missing DSOs and 3/3 greedy determinism.
- **Remaining gates for promotion:** Bare-metal SmoothKernel boot on Arc A770/B580 or Core Ultra hardware, plus Level Zero / SYCL (`oneAPI`) compute qualification.

## Tracking current Mesa, firmware, and vendor runtimes

Debian Trixie freezes GPU userspace at release, while LLM runtimes need current RADV/ANV shaders, firmware, and HIP/CUDA releases. SmoothLLM keeps the Debian 13 base and pulls only qualified GPU packages from pinned channels ([CHANNELS.md](CHANNELS.md)). Versions as of 2026-12-10:

| Component | Debian Trixie | `trixie-backports` | Vendor Debian 13 repo |
|---|---|---|---|
| Mesa (RADV, ANV, NVK) | `25.0.7` | **`26.1.6-1~bpo13+1`** | Upstream `26.3.x` |
| `firmware-amd-graphics` | `20250410` | **`20260916-1~bpo13+1`** | `linux-firmware.git` |
| AMD ROCm | `5.7` / `6.1` (too old) | None | **`TheRock` (default, SmoothAPT)** / legacy `10.2.0` (`stable.repo.amd.com`) |
| NVIDIA CUDA | None | None | **`13.5.1`** + driver **`620.70.10`** |

When `trixie-backports` lags a required Mesa fix, SmoothLLM will consume SmoothKernel's shared Rakuen Mesa pipeline ([GRAPHICS.md](https://github.com/RakuenSoftware/smoothkernel/blob/main/docs/GRAPHICS.md)) from `smoothapt`.

## Runtime layout and isolation

Prefer SmoothLLM's isolated runtime prefix (`/opt/smoothllm/therock`) or normal vendor paths (`/opt/rocm/core-10.2`, `/usr/local/cuda-13.5`) with unit-scoped `ROCM_PATH` / `RPATH` rather than global `LD_LIBRARY_PATH` or `LD_PRELOAD`. Python virtual environments do not isolate native shared-library ABI; verify live process mappings with `smoothllm-diag abi --pid <pid>`.

```mermaid
flowchart TD
    Unit["systemd Engine Unit (RenderedLaunchSpec.env)"] --> TR["/opt/smoothllm/therock (Default AMD TheRock: gfx906, gfx1100+)"]
    Unit --> LEG["/opt/rocm/core-10.2 (Legacy Qualified ROCm 10.2)"]
    Unit --> CU["/usr/local/cuda-13.5 (NVIDIA CUDA 13.5, open DKMS 620)"]
    Unit --> MESA["Mesa 26.1.6 backports (RADV / Intel ANV Vulkan)"]
    TR & LEG & CU & MESA --> ABI["smoothllm-diag abi --pid <pid> (0 missing DSOs, 0 generation mixing)"]
```

## References

- [AMD ROCm 10 documentation](https://rocm.docs.amd.com/)
- [NVIDIA CUDA compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/)
- [Intel Compute Runtime](https://github.com/intel/compute-runtime) and [llama.cpp SYCL](https://github.com/ggml-org/llama.cpp/blob/master/docs/backend/SYCL.md)
- [SmoothKernel graphics pipeline](https://github.com/RakuenSoftware/smoothkernel/blob/main/docs/GRAPHICS.md)
