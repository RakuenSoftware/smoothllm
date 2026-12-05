# Roadmap

Design-stage milestones, not delivery commitments.

| Milestone | Scope | Exit criteria |
|---|---|---|
| 0.1 | Debian/SmoothKernel bootable headless image, hardware probe, native llama.cpp CPU/HIP/CUDA/SYCL/Vulkan, SmoothGUI integration contract | Boot and correct inference on qualified AMD, NVIDIA and Intel reference systems; recovery path |
| 0.2 | Hardware calibration, native build variants, benchmark suite, runtime manifests | Reproducible baselines and persisted profiles; measurable comparisons |
| 0.3 | Topology-aware placement, hybrid memory, multi-GPU and tuning | Correctness and stability under pressure; placement and fallback validated |
| 0.4 | Additional engines, management and inference APIs, versioned updates | Engine capability contracts, authenticated endpoints, upgrade/rollback |
| 0.5 | Advanced kernel research, concurrent serving, optional memory/agent integrations and qualified NPU orchestration | Isolated BORE and tuning measurements; resource isolation |
| 1.0 | Qualified appliance | Published support matrix, reproducible releases, signed packages, regression gates, documented recovery |
| 2.x | Optional distributed inference, heterogeneous accelerator research | Explicit network/topology qualification |

## Immediate work
1. Inspect SmoothGUI and shared installer/APT/signing contracts; do not duplicate them.
2. Establish AMD, NVIDIA and Intel hardware CI and compatibility manifest schema.
3. Qualify in-tree AMDGPU against ROCm and NVIDIA DKMS against shared kernel; qualify Intel Xe/i915 with NEO/Level Zero/SYCL; retain Vulkan/CPU fallback.
4. Implement probe and benchmark harness before speculative tuning.
5. Establish BORE A/B baseline and evaluate shared kernel config changes with other Smooth flavors.
6. Implement native runtime activation/rollback and minimal orchestration, then expose management through SmoothGUI.

Open decisions: exact driver/runtime versions, supported GPU list, implementation language, package names, API schema, SmoothGUI extension mechanism, hardware CI availability, signing readiness, redistribution review, benchmark thresholds. No separate kernel fork or frontend planned. Optional containers remain available where dependency compatibility requires them.
