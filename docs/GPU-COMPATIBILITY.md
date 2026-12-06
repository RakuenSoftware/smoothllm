# GPU compatibility and native runtimes

Status: proposed distribution packaging and qualification plan. Native compute stacks must work with unmodified upstream applications ([targets](SCOPE.md#application-targets)); no SmoothLLM-specific adapters are required. Vendor support and SmoothLLM validation are distinct. No GPU combination is certified yet.

## AMD
Prefer SmoothKernel in-tree AMDGPU/KFD with matching linux-firmware-smooth. Existing kernel config enables AMDGPU, HSA/KFD, SVM and HMM. Expose /dev/kfd and appropriate /dev/dri/renderD* nodes with least privilege. Do not blindly install vendor amdgpu-dkms over the shared driver. AMD's container instructions use a host driver; an Ubuntu container resolves userspace dependencies, not kernel ABI/driver incompatibility. Independently validate in-tree driver compatibility with each ROCm release; if incompatible, retain a known-good shared kernel/runtime or qualify a vendor driver path before shipping.

ROCm general compatibility includes Debian 13 for some releases and hardware; Radeon/Ryzen matrices are separate. Check exact GPU, gfx target, kernel, firmware, glibc and framework. RX 7900 XTX (gfx1100) is a priority test target, not a blanket support promise. Package HIP, HSA, rocBLAS/hipBLAS and RCCL as required. Validate native llama.cpp HIP on AMD's ROCm 10.x Debian 13 packages and RADV/Vulkan (Mesa 26.1 from backports) as an independent alternative ([results](BUILD-PACKAGING-RESEARCH.md#amd-rocm-102-and-mesa-261-2026-12-06)), then then PyTorch and vLLM (versioned isolated environments where needed). Compare actual inference and correctness; do not assume HIP wins. Test peer access and RCCL on real topology.

## NVIDIA
Verified on the reference RTX 5080 (Blackwell, sm_120): NVIDIA's `debian13` repository with open module 615.71.09 and CUDA 13.5 runs current llama.cpp correctly ([results](BUILD-PACKAGING-RESEARCH.md#nvidia-cuda-135-on-the-rtx-5080-2026-12-06)). Track the newest driver (620.70.10 as of 2026-12-06) and toolkit (13.5) through the same pinned-channel and qualification process as ROCm. Use supported Debian driver packages or official NVIDIA repository; choose open kernel modules on supported Turing+ hardware and compatible proprietary branches for older GPUs. Open modules still require proprietary userspace and firmware. Match kernel modules with libcuda/NVML and compatible CUDA runtime, cuBLAS, NCCL and cuDNN. Install versioned headers, build DKMS and sign modules through shared Secure Boot infrastructure. Validate module load, device enumeration and compute, not just compilation. Do not require full CUDA toolkit on hosts running prebuilt engines. Use NVIDIA Container Toolkit when isolated frameworks need it. Never mix driver branches or override system libcuda with incompatible bundled libraries.

## Intel
Use upstream i915 and Xe drivers according to the supported PCI ID and kernel/runtime combination. SmoothKernel AMD64 currently enables both as modules, Xe GPUSVM and PAGEMAP, Intel IOMMU/SVM, P-state, idle and hardware feedback. INTEL_VPU was not found in the inspected configuration; investigate the upstream NPU driver, firmware and generated config before enabling NPU support. Do not force-probe unsupported hardware by default.

Qualify Intel Compute Runtime (NEO), Intel Graphics Compiler (IGC), Level Zero loader and GPU driver, OpenCL where required, oneAPI DPC++/SYCL runtime, oneMKL and oneDNN as needed. Mesa ANV provides an independent Vulkan path. Maintain versioned native Intel environments and use isolated userspace only where needed. Verify driver/runtime compatibility, firmware, device enumeration, actual compute and numerical correctness. A loader alone is not a working compute stack.

Start with llama.cpp SYCL and Vulkan on Arc A-series (A770 16 GB), B-series (B580), and Core Ultra integrated graphics. Qualify PyTorch XPU, OpenVINO and vLLM XPU separately; use oneCCL or backend-specific collectives only where supported. Intel Data Center GPUs are additional qualification targets. Test multi-GPU transfers, shared-memory allocation, sustained compute, resets and upgrade/rollback. Integrated GPUs share system memory bandwidth and capacity; avoid double counting or assuming zero-copy behavior.

OpenVINO CPU/GPU/NPU is an additional inference path. Qualify NPU driver and userspace separately; initially target supported low-power auxiliary models (embeddings/classification), not arbitrary large LLMs. Validate operator coverage, precision, memory limits, correctness and energy per task. No cross-vendor tensor parallelism promise.

References: [Intel Compute Runtime](https://github.com/intel/compute-runtime), [Level Zero](https://github.com/oneapi-src/level-zero), [llama.cpp SYCL](https://github.com/ggml-org/llama.cpp/blob/master/docs/backend/SYCL.md), [OpenVINO](https://docs.openvino.ai/), [PyTorch XPU](https://docs.pytorch.org/docs/stable/notes/get_start_xpu.html).

## Tracking current Mesa, firmware and ROCm

Trixie freezes the GPU userspace at release, and inference needs it current: new RADV and Vulkan features, new GPU support, firmware fixes and ROCm's llama.cpp minimum (HIP 6.3 or newer). SmoothLLM keeps the Debian base and replaces the GPU userspace on a separate, pinned and rollback-able channel. Versions as of 2026-12-06:

| Component | Trixie | trixie-backports | sid | Upstream / vendor |
|---|---|---|---|---|
| Mesa (RADV, ANV, NVK) | 25.0.7 | 26.1.6 | 26.2.8 (LLVM 22) | 26.3.1 |
| `firmware-amd-graphics` | 20250410 | 20260916 | 20261019 | linux-firmware.git |
| libdrm | 2.4.124 | — | 2.4.134 | — |
| ROCm | HIP 5.7 / ROCr 6.1 (Debian) | — | — | **10.2.0** (AMD, native `debian13` repo; HIP 7.17) |

**Mesa and firmware.** Reuse SmoothKernel's planned graphics pipeline ([GRAPHICS.md](https://github.com/RakuenSoftware/smoothkernel/blob/main/docs/GRAPHICS.md)) rather than building a SmoothLLM-specific one. That pipeline is a Rakuen Mesa rebuilt from upstream tags with kisak-mesa's Debian packaging, plus `linux-firmware-smooth` from linux-firmware.git, both in smoothapt's shared `common` suite behind an APT pin. It is designed for HTPC and Desktop and is not built yet, so SmoothLLM would be its first consumer. Steps:

1. **Now, at no build cost:** trixie-backports Mesa 26.1 and `firmware-amd-graphics` 20260916, both Debian-maintained.
2. **When backports lags a needed fix:** the Rakuen Mesa rebuild tracking upstream point releases (26.3.x today). The LLVM requirement is less of an obstacle than GRAPHICS.md assumes: Trixie main already ships `libllvm22` (22.1.8~deb13u5), which sid's Mesa 26.2 links against, so a current Mesa can build against Debian's own LLVM 22 without a Rakuen LLVM pipeline. Verify this per Mesa release.
3. Keep libdrm in step with Mesa's minimum (sid has 2.4.134), and rebuild it alongside Mesa when needed.

**ROCm.** Track AMD's current production release: **10.2.0** as of this date. ROCm 10 is built with TheRock and released roughly every six weeks.

- AMD now publishes a **native Debian 13 repository**: `https://stable.repo.amd.com/rocm/core/packages/debian13/`, suite `stable`, key `https://stable.repo.amd.com/rocm/gpg/packages.gpg`. Packages are versioned and per-architecture: `amdrocm10.2-gfx1100` (runtime) and `amdrocm-core-sdk10.2-gfx1100` (SDK), or the all-architecture `amdrocm-core-sdk10.2`. They install under `/opt/rocm/core-10.2`. The legacy `repo.radeon.com/rocm/apt/` stream ended at 7.2.4 and is not used.
- ROCm 10.2 was physically verified on the reference workstation's 7900 XTX: enumeration, HIP and rocBLAS correctness, and an upstream llama.cpp HIP build and run with no workarounds ([results](BUILD-PACKAGING-RESEARCH.md#amd-rocm-102-and-mesa-261-2026-12-06)).
- Channel: `smoothllm-rocm-repo` adds AMD's `debian13` repository with a pinned key and blocks the unversioned `amdrocm`/`amdrocm-core-sdk` metapackages, which would follow AMD's newest release unqualified. Install one exact minor release (for example `amdrocm-core-sdk10.2-*`). See [CHANNELS](CHANNELS.md). Nothing is mirrored: smoothapt only republishes packages built by Smooth* pipelines. Promote each six-weekly release through the qualification gates below. Use the in-tree SmoothKernel amdgpu/KFD, never `amdgpu-dkms`. Install the per-architecture variant for detected GPUs, or the all-architecture variant in images meant for unknown hardware.
- Debian's ROCm 5.7/6.1 remains only as a fallback runtime; it is too old for current llama.cpp HIP.
- Never mix generations: each llama.cpp or vLLM build links exactly one ROCm, and Debian's ROCm 5.x libraries must never be on the same application's load path.

The channel packages (`smoothllm-rocm-repo`, `smoothllm-cuda-repo`, `smoothllm-mesa-backports`) are built, checked against the live vendor repositories and released from this repository for smoothapt's `smoothllm` suite ([CHANNELS](CHANNELS.md)). Still needed: testing-to-stable promotion and rollback to the previous Mesa/ROCm set. A broken GPU userspace is user-visible immediately.

## Native runtime layout
Prefer standard Debian/vendor package integration and normal upstream application installation. Where dependency conflicts require parallel runtime versions, evaluate /opt/smoothllm/runtimes/{rocm,cuda,sycl,openvino,vulkan,cpu}/<version> as an optional packaging layout, not a mandatory application launcher or engine manager. Immutable versioned manifests record dependencies, ABI, GPU targets, source, hashes, license and tested combinations. Use scoped loader paths/RPATH and per-process environments; Python virtual environments alone do not isolate native ABI dependencies. Avoid global LD_LIBRARY_PATH changes. Host driver libraries remain matched to the installed driver. Support package upgrades, previous-version retention and rollback. Mixed AMD/NVIDIA/Intel hosts must permit normal application-controlled device selection; cross-vendor tensor parallelism is not assumed.

## Qualification
Record kernel/config/patch revision, firmware, PCI IDs, GPU architecture, driver branch, runtime, engine, OS/glibc, topology, test results and support tier (experimental, qualified, unsupported). Test boot, module signing, enumeration, compute correctness, allocation pressure, single/multi-GPU inference, peer transfers versus host staging, sustained thermal load, reset/recovery, suspend if supported, upgrade and rollback. Test CPU and Vulkan fallback and normal upstream application installation and execution without custom adapters. Use physical GPU CI runners; emulation/build tests are insufficient. Stable releases require passing the matrix, including OpenZFS compatibility where applicable. Keep previous validated shared kernel rather than permanent flavor fork; security fixes need timely qualification.

Review redistribution rights for firmware, CUDA libraries, model weights and third-party engines; fetch from official sources when redistribution is not permitted. Preserve notices and source obligations.

## References
- [Install ROCm 10.1.0](https://rocm.docs.amd.com/en/docs-10.1.0/install/rocm.html?fam=all)
- [ROCm 10.1.0 release notes](https://rocm.docs.amd.com/en/docs-10.1.0/about/release-notes.html)
- [Transition from the legacy ROCm release stream](https://rocm.docs.amd.com/en/docs-10.1.0/about/transition-guide-TheRock.html)
- [ROCm Radeon/Ryzen documentation](https://rocm.docs.amd.com/projects/radeon-ryzen/en/latest/)
- [ROCm documentation](https://rocm.docs.amd.com/)
- [NVIDIA driver installation guide](https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/)
- [CUDA compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/)
- [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/)
- [SmoothKernel graphics](https://github.com/RakuenSoftware/smoothkernel/blob/main/docs/GRAPHICS.md)
