# Roadmap

Design-stage milestones, not delivery commitments.

| Milestone | Scope | Exit criteria |
|---|---|---|
| 0.1 | Headless Debian/SmoothKernel image, native CPU/HIP/CUDA/SYCL/Vulkan packages, SmoothGUI administration | Boot and run unmodified upstream inference software on qualified AMD/NVIDIA/Intel hardware; recovery |
| 0.2 | Reproducible OS benchmark suite, hardware diagnostics, driver/runtime manifests | Controlled Debian/Ubuntu/CachyOS comparisons and compatibility evidence |
| 0.3 | Shared kernel experiments and LLM-specific system tuning | Isolated BORE, memory, NUMA and power measurements; safe defaults and rollback |
| 0.4 | Optimized userspace packages and architecture-specific builds | ABI, correctness, security updates and measured performance |
| 0.5 | Broader hardware/application qualification, optional OpenVINO/NPU support | Native upstream application compatibility and sustained-load tests |
| 1.0 | Qualified performance-oriented distribution | Published support matrix, reproducible signed releases, regression gates and recovery |

## Immediate work

1. Inspect SmoothKernel build/patch/config pipeline and shared installer/APT/signing contracts.
2. Resolve Debian package dependency closure for AMD, NVIDIA and Intel native compute stacks; qualify physical hardware.
3. Establish stock OS and matched BORE A/B baselines with unmodified applications.
4. Investigate kernel patches, memory/NUMA policies, optimized libraries and compiler settings individually.
5. Package validated system defaults and expose administration through SmoothGUI.

Open decisions: exact driver versions, hardware CI, package variants, SmoothGUI integration, signing readiness, redistribution and benchmark thresholds. No custom inference daemon, model placement planner, engine adapter framework or inference API is planned. Application-level orchestration is outside scope.
