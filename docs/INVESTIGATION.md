# Initial feasibility investigation

Status: desk research only. Scope corrected to OS engineering, not inference orchestration.

## Existing evidence

SmoothKernel provides BORE, NUMA, preemption, AMDGPU/KFD, Intel Xe/i915, HMM and other relevant capabilities. Its inspected AMD64 config lacks PCI_P2PDMA, CGROUP_DMEM and IOMMUFD; evaluate rather than enable indiscriminately. BTF retention and Intel NPU driver support need investigation.

AMD general ROCm Debian support is not blanket Radeon support. CUDA requires matching host driver libraries/modules and DKMS qualification. Intel SYCL requires compatible NEO/IGC/Level Zero and Xe/i915. Vulkan is an independent fallback where supported. No hardware tuple is certified.

llama.cpp already exposes device selection, NUMA, tensor overrides, MoE offload, split modes and memory fitting. This confirms these functions belong to upstream applications, not SmoothLLM. Keep their settings fixed for OS comparisons. GPU fence waits and CPU/GPU transfers are potential bottlenecks to profile, not justification for building an orchestration layer.

## Research workstreams

| Workstream | Investigation | Evidence required |
|---|---|---|
| Shared kernel | Audit build pipeline, CachyOS patches, BORE, preemption, timer, memory and device config | Matched kernel builds and physical A/B results |
| Native compute | Debian dependency closure, driver ABI, firmware, signing, runtime packaging | Reproducible install and upstream application smoke tests |
| Userspace | glibc, allocators, BLAS, compiler, Mesa, ISA variants, PGO/LTO | ABI/correctness and isolated benchmark results |
| System defaults | NUMA, memory reclaim, huge pages, CPU power, IRQ, storage/cache and idle services | Measured performance, stability and rollback |
| Distribution | Shared installer, APT, SmoothGUI, release/recovery | Bootable image and normal application installation |
| Benchmarking | Debian, Ubuntu, CachyOS, SmoothLLM with fixed application/model | Raw results, variance, correctness and energy |

Prioritize kernel engineering, native GPU compatibility and system-level measurement. Profile with perf/tracepoints and vendor tools to distinguish scheduler wait, memory stalls and GPU synchronization. Application fixes, if warranted, belong upstream and are not required for OS functionality.

## References

- [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel)
- [ROCm compatibility](https://rocm.docs.amd.com/en/latest/compatibility/compatibility-matrix.html)
- [NVIDIA CUDA compatibility](https://docs.nvidia.com/deploy/cuda-compatibility/)
- [Intel Compute Runtime](https://github.com/intel/compute-runtime)
- [llama.cpp](https://github.com/ggml-org/llama.cpp)
- [vLLM](https://github.com/vllm-project/vllm)
- [CachyOS kernel patches](https://github.com/CachyOS/kernel-patches)

Outstanding: exact package dependency closure, physical hardware runners, kernel builds, signed module tests, SmoothGUI contract and benchmark results. Radiance's exact upstream repository/version should be identified before qualification. No measured gains or compatibility claims.
