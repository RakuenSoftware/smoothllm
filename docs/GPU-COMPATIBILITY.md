# GPU compatibility and native runtimes

Status: proposed qualification plan. Vendor support and SmoothLLM validation are distinct. No GPU combination is certified yet.

## AMD
Prefer SmoothKernel in-tree AMDGPU/KFD with matching linux-firmware-smooth. Existing kernel config enables AMDGPU, HSA/KFD, SVM and HMM. Expose /dev/kfd and appropriate /dev/dri/renderD* nodes with least privilege. Do not blindly install vendor amdgpu-dkms over the shared driver. AMD's container instructions use a host driver; an Ubuntu container resolves userspace dependencies, not kernel ABI/driver incompatibility. Independently validate in-tree driver compatibility with each ROCm release; if incompatible, retain a known-good shared kernel/runtime or qualify a vendor driver path before shipping.

ROCm general compatibility includes Debian 13 for some releases and hardware; Radeon/Ryzen matrices are separate. Check exact GPU, gfx target, kernel, firmware, glibc and framework. RX 7900 XTX (gfx1100) is a priority test target, not a blanket support promise. Package HIP, HSA, rocBLAS/hipBLAS and RCCL as required. Validate native llama.cpp HIP first, RADV/Vulkan as independent alternative, then PyTorch and vLLM (versioned isolated environments where needed). Compare actual inference and correctness; do not assume HIP wins. Test peer access and RCCL on real topology.

## NVIDIA
Use supported Debian driver packages or official NVIDIA repository; choose open kernel modules on supported Turing+ hardware and compatible proprietary branches for older GPUs. Open modules still require proprietary userspace and firmware. Match kernel modules with libcuda/NVML and compatible CUDA runtime, cuBLAS, NCCL and cuDNN. Install versioned headers, build DKMS and sign modules through shared Secure Boot infrastructure. Validate module load, device enumeration and compute, not just compilation. Do not require full CUDA toolkit on hosts running prebuilt engines. Use NVIDIA Container Toolkit when isolated frameworks need it. Never mix driver branches or override system libcuda with incompatible bundled libraries.

## Native runtime layout
Proposed /opt/smoothllm/runtimes/{rocm,cuda,vulkan,cpu}/<version> and /opt/smoothllm/engines/<engine>/<version>. Immutable versioned manifests record dependencies, ABI, GPU targets, source, hashes, license and tested combinations. Use scoped loader paths/RPATH and per-process environments; Python virtual environments alone do not isolate native ABI dependencies. Avoid global LD_LIBRARY_PATH changes. Host driver libraries remain matched to the installed driver. Atomic activation, previous-version retention and rollback. Mixed AMD/NVIDIA hosts get separate device and runtime allocations; cross-vendor tensor parallelism is not assumed.

## Qualification
Record kernel/config/patch revision, firmware, PCI IDs, GPU architecture, driver branch, runtime, engine, OS/glibc, topology, test results and support tier (experimental, qualified, unsupported). Test boot, module signing, enumeration, compute correctness, allocation pressure, single/multi-GPU inference, peer transfers versus host staging, sustained thermal load, reset/recovery, suspend if supported, upgrade and rollback. Test CPU and Vulkan fallback. Use physical GPU CI runners; emulation/build tests are insufficient. Stable releases require passing the matrix, including OpenZFS compatibility where applicable. Keep previous validated shared kernel rather than permanent flavor fork; security fixes need timely qualification.

Review redistribution rights for firmware, CUDA libraries, model weights and third-party engines; fetch from official sources when redistribution is not permitted. Preserve notices and source obligations.

## References
- [ROCm compatibility matrix 7.2.4](https://rocm.docs.amd.com/en/docs-7.2.4/compatibility/compatibility-matrix.html)
- [ROCm Radeon/Ryzen documentation](https://rocm.docs.amd.com/projects/radeon-ryzen/en/latest/)
- [ROCm documentation](https://rocm.docs.amd.com/)
- [NVIDIA driver installation guide](https://docs.nvidia.com/datacenter/tesla/driver-installation-guide/)
- [CUDA compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/)
- [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/)
- [SmoothKernel graphics](https://github.com/RakuenSoftware/smoothkernel/blob/main/docs/GRAPHICS.md)
