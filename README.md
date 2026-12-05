# SmoothLLM

SmoothLLM is a planned bare-metal Linux distribution optimized for local LLM inference. Its purpose is to run existing software such as llama.cpp, vLLM and Radiance with a reliable native compute environment and measurable operating-system performance improvements.

Based on Debian Trixie and [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel), SmoothLLM reuses SmoothGUI for system administration and the shared packaging, installer and release infrastructure. Think of the performance-oriented distribution approach of CachyOS, applied specifically to LLM workloads.

## Design goals

- Optimize the shared kernel for inference, including BORE, memory management, CPU scheduling and accelerator support.
- Provide maintained native AMD ROCm, NVIDIA CUDA, Intel SYCL/Level Zero, Vulkan and CPU compute stacks.
- Evaluate optimized userspace libraries and architecture-specific packages.
- Minimize background overhead and tune memory, NUMA, storage, power and thermal policies.
- Run unmodified inference applications through their normal interfaces; containers are optional.
- Demonstrate improvements through controlled, reproducible OS comparisons.

SmoothLLM is not an inference engine, model manager, inference API or orchestration platform. Applications retain ownership of model placement, batching, tensor execution and scheduling.

## Documentation

| Document | Scope |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Distribution boundaries, shared infrastructure and system administration |
| [GPU compatibility](docs/GPU-COMPATIBILITY.md) | Native accelerator stacks and qualification |
| [Performance](docs/PERFORMANCE.md) | Kernel, userspace and system tuning |
| [Benchmarks](docs/BENCHMARKS.md) | Controlled OS comparisons and release gates |
| [Roadmap](docs/ROADMAP.md) | Development milestones and acceptance criteria |
| [Investigation](docs/INVESTIGATION.md) | Research findings and prioritized experiments |
| [Kernel and userspace research](docs/KERNEL-USERSPACE-RESEARCH.md) | Verified kernel capabilities, compiler and memory experiments, Debian library variants |
| [Build and packaging research](docs/BUILD-PACKAGING-RESEARCH.md) | Build pipeline audit and native compute dependency qualification |
| [System tuning research](docs/SYSTEM-TUNING-RESEARCH.md) | TuneD, systemd, topology and measurement experiments |
| [Accelerator and I/O research](docs/ACCELERATOR-IO-RESEARCH.md) | GPU memory, PCIe peer DMA and model loading |
| [UMA and release research](docs/UMA-RELEASE-RESEARCH.md) | Shared-memory accelerators and kernel/driver qualification |
| [Coherent memory research](docs/COHERENT-MEMORY-RESEARCH.md) | Intel USM, NVIDIA ATS/CDMM and memory tiering |
| [CPU topology research](docs/CPU-TOPOLOGY-RESEARCH.md) | ISA, bandwidth, resctrl and CPU power qualification |
| [Serving latency research](docs/SERVING-LATENCY-RESEARCH.md) | Network queues, interrupts and kernel housekeeping |
| [Linux 7.4 integration](docs/LINUX-7.4-INTEGRATION.md) | RC source handling, patch audit and qualification |
| [Kernel profile training](docs/KERNEL-PROFILE-TRAINING.md) | AutoFDO, Propeller, training and holdout validation |
| [Userspace ABI research](docs/USERSPACE-ABI-RESEARCH.md) | Library dispatch, dependency reachability and ABI qualification |

## Status

Design stage. Linux 7.4 is the target kernel baseline. No hardware qualification or measured performance improvements are claimed.

## License

See [LICENSE](LICENSE). Third-party components retain their respective licenses.
