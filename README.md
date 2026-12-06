# SmoothLLM

SmoothLLM is a planned bare-metal Linux distribution for local LLM inference. It is based on Debian Trixie and [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel). Think of CachyOS's performance-oriented approach, applied to inference and held to measured evidence.

Its first deliverable is a **qualified native compute environment**: coherent, signed and recoverable ROCm/HIP, Vulkan and CPU stacks (CUDA and SYCL/Level Zero later) on which unmodified llama.cpp and vLLM install and run through their normal interfaces. Performance tuning comes second. Kernel, userspace and system defaults ship only where controlled OS comparisons against Debian, Ubuntu and CachyOS show a benefit beyond run-to-run variance. See [Scope](docs/SCOPE.md) for what SmoothLLM delivers, what it deliberately does not, and the evidence rules every document follows.

SmoothLLM shares the Smooth* infrastructure: SmoothKernel (kernel), [smoothiso](https://github.com/RakuenSoftware/smoothiso) (installer), [smoothapt](https://github.com/RakuenSoftware/smoothapt) (APT archive) and the [SmoothGUI](https://github.com/RakuenSoftware/smoothgui) component library for its administration UI ([Architecture](docs/ARCHITECTURE.md)).

## Documentation

| Document | Scope |
|---|---|
| [Scope](docs/SCOPE.md) | Deliverables, non-goals, application targets, evidence standard, guardrails |
| [Architecture](docs/ARCHITECTURE.md) | Distribution boundaries, shared infrastructure and system administration |
| [Roadmap](docs/ROADMAP.md) | Milestones, hardware ordering and immediate work |
| [GPU compatibility](docs/GPU-COMPATIBILITY.md) | Native accelerator stacks and qualification |
| [Performance](docs/PERFORMANCE.md) | Kernel, userspace and system tuning hypotheses |
| [Benchmarks](docs/BENCHMARKS.md) | Controlled OS comparisons and release gates |
| [Investigation](docs/INVESTIGATION.md) | Feasibility findings and research workstreams |
| [Kernel and userspace research](docs/KERNEL-USERSPACE-RESEARCH.md) | Verified kernel capabilities, compiler and memory experiments, Debian library variants |
| [Build and packaging research](docs/BUILD-PACKAGING-RESEARCH.md) | SmoothKernel build audit and native compute dependency qualification |
| [System tuning research](docs/SYSTEM-TUNING-RESEARCH.md) | TuneD, systemd, topology and measurement experiments |
| [Accelerator and I/O research](docs/ACCELERATOR-IO-RESEARCH.md) | GPU memory, PCIe peer DMA and model loading |
| [UMA and release research](docs/UMA-RELEASE-RESEARCH.md) | Shared-memory accelerators and kernel/driver qualification |
| [Coherent memory research](docs/COHERENT-MEMORY-RESEARCH.md) | Intel USM, NVIDIA ATS/CDMM and memory tiering |
| [CPU topology research](docs/CPU-TOPOLOGY-RESEARCH.md) | ISA, bandwidth, resctrl and CPU power qualification |
| [Serving latency research](docs/SERVING-LATENCY-RESEARCH.md) | Network queues, interrupts and kernel housekeeping |
| [Linux 7.4 integration](docs/LINUX-7.4-INTEGRATION.md) | RC source handling, patch audit, qualification and snapshot refresh |
| [Kernel profile training](docs/KERNEL-PROFILE-TRAINING.md) | AutoFDO, Propeller, training and holdout validation |
| [Userspace ABI research](docs/USERSPACE-ABI-RESEARCH.md) | Library dispatch, dependency reachability and ABI qualification |

## Status

Design stage. Linux 7.4 is the target kernel baseline. Milestone 0.1 targets AMD (RX 7900 XTX, gfx1100), Vulkan and CPU on the reference workstation. No hardware qualification or measured performance improvement is claimed.

## License

See [LICENSE](LICENSE). Third-party components retain their respective licenses.
