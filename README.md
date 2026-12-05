# SmoothLLM

SmoothLLM is a planned open-source operating system for local AI inference, designed to extract maximum performance from bare-metal hardware. It extends the Smooth ecosystem rather than creating another independent Linux distribution.

Based on Debian Trixie and [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel), SmoothLLM will reuse the existing SmoothGUI web interface and shared packaging, installer and release infrastructure. Its focus is hardware-aware inference: CPU, GPU, memory, storage and interconnect optimization across consumer and workstation hardware.

## Design goals

- Native ROCm, CUDA, Intel SYCL/Level Zero, Vulkan and CPU execution, with optional isolated runtimes where compatibility requires them.
- One shared kernel, including BORE and independently validated heterogeneous compute improvements.
- Automatic hardware discovery, benchmarking, calibration and topology-aware model placement.
- Runtime-independent inference orchestration and architecture-specific binaries.
- Minimal background overhead; management outside the inference data path.
- Reproducible performance measurements, versioned compatibility matrices and safe updates.

SmoothLLM is not an inference engine. It coordinates existing engines and optimizes the environment in which they execute. No mandatory desktop, containers, cloud account or agent framework.

## Documentation

| Document | Scope |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | System boundaries, SmoothGUI, services and installation |
| [GPU compatibility](docs/GPU-COMPATIBILITY.md) | ROCm, CUDA, Intel compute, Vulkan, native runtimes and release qualification |
| [Performance design](docs/PERFORMANCE.md) | BORE, kernel changes, calibration, topology and memory placement |
| [Benchmarks](docs/BENCHMARKS.md) | Baselines, workloads, metrics and release gates |
| [Roadmap](docs/ROADMAP.md) | Milestones, acceptance criteria and open decisions |

| [Investigation](docs/INVESTIGATION.md) | Initial upstream findings and qualification experiments |

## Status

Design stage. The documentation describes intended architecture, not implemented functionality or measured performance improvements. GPU compatibility and performance must be established on physical hardware before release.

## License

See [LICENSE](LICENSE). Third-party components retain their respective licenses.
