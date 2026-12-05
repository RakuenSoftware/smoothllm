# Initial feasibility investigation — 2026-12-05

Status: desk research; no physical hardware or benchmark results.

## Findings
- AMD's general ROCm matrix includes Debian 13 for selected hardware, not blanket Radeon support. An upstream community report describes gfx1100 installation on Debian 13 but does not establish vendor support or inference correctness. Qualify exact kernel/firmware/runtime tuples; test in-tree KFD first.
- CUDA requires matching host driver libraries and kernel modules; qualify DKMS/signing and actual compute. Intel SYCL requires NEO/IGC/Level Zero and compatible Xe/i915; Vulkan is an independent fallback where supported, not guaranteed universal.
- llama.cpp already exposes device enumeration, NUMA policy, tensor overrides, CPU MoE offload, expert caching, GPU layer counts, split mode, tensor split, memory fitting and load modes. Pin engine revisions and discover supported options rather than assume stable flags.
- SYCL exposes architecture-specific builds, XMX, staged uploads, Level Zero allocation and attention options. Treat these as calibration candidates, not global defaults.
- Upstream discussion identifies synchronous GPU-to-CPU MoE transfers as a possible bottleneck. Reproduce with traces before changing engine or kernel; contribute fixes upstream where appropriate.

## First implementation investigation
| Work item | Experiment | Acceptance |
|---|---|---|
| GPU qualification | Native CPU/Vulkan/HIP/CUDA/SYCL smoke tests, exact driver tuple | Correct output, stable load, recorded provenance |
| Topology | hwloc/sysfs, PCI BDF and NUMA mapping, vendor enumeration | Stable device identities, no double-counted shared memory |
| Placement | llama.cpp device, layer, tensor, MoE and fit controls | Feasible configurations, correctness, measured objective |
| Scheduler | Matched BORE on/off under idle and contended loads | Repeated TTFT, throughput, p95/p99 token latency |
| Memory | CPU bandwidth, host/device and peer transfer, NUMA policy | Measured topology cost matrix |
| Packaging | Versioned runtime manifests, loader isolation and rollback | Reproducible activation without global library conflicts |

Prioritize placement and backend choice before speculative kernel patches. Measure scheduler wait, GPU fence waits, memory stalls and transfer bandwidth to distinguish bottlenecks. Use perf/tracepoints and vendor profilers where supported. Compare baseline and tuned runs with identical model and engine revision. Keep correctness, thermal stability and recovery as hard gates.

## Sources
- [AMD ROCm compatibility](https://rocm.docs.amd.com/en/latest/compatibility/compatibility-matrix.html)
- [AMD Radeon on Debian discussion](https://github.com/ROCm/TheRock/discussions/8004) (community report, not certification)
- [llama.cpp CLI](https://github.com/ggml-org/llama.cpp/blob/master/tools/cli/README.md)
- [llama.cpp server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
- [llama.cpp SYCL](https://github.com/ggml-org/llama.cpp/blob/master/docs/backend/SYCL.md)
- [MoE transfer discussion](https://github.com/ggml-org/llama.cpp/discussions/31811) (hypothesis requiring reproduction)

## Outstanding
Exact runtime package versions and dependency closure, SmoothGUI integration contract, physical AMD/NVIDIA/Intel runners, kernel build and signed module tests, benchmark results. No compatibility or speed claims yet.
