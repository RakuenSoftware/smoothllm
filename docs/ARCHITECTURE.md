# Architecture

Status: proposed distribution design.

SmoothLLM is the LLM-focused flavor of the Smooth ecosystem, based on Debian Trixie and the shared SmoothKernel. Its product is the operating environment, not an inference service. Existing applications (llama.cpp, vLLM, Radiance and others) run through their normal interfaces without SmoothLLM-specific integration.

```mermaid
flowchart TD
 A[Unmodified inference applications] --> B[Native compute runtimes and optimized userspace]
 B --> C[SmoothKernel and system tuning]
 C --> D[Bare-metal hardware]
 G[SmoothGUI system administration] --> E[Distribution configuration and diagnostics]
 E --> B
 E --> C
```

## Responsibilities

- SmoothKernel: shared kernel builds, BORE and other scheduler research, memory and device support, firmware/Mesa infrastructure, DKMS and signing.
- SmoothLLM: flavor packages, native compute stack qualification, optimized userspace, system tuning defaults, hardware diagnostics, installation and release testing.
- SmoothGUI: existing system administration and web interface; reuse its established integration contract rather than build a new frontend.
- Shared infrastructure: installer, APT repositories, release tooling and recovery.

One shared kernel per architecture remains the default. Flavor-specific policies belong in packages, sysctls, udev and service configuration. Shared kernel changes must be tested against other Smooth flavors.

## Scope boundaries

Applications own model loading, placement, quantization, KV cache, tensor execution, batching, inference scheduling, serving APIs and model lifecycle. SmoothLLM does not introduce a mandatory inference daemon, engine adapter, model catalog, placement planner, proxy, cluster scheduler, agent framework or chatbot. Optional upstream applications may be packaged for convenience without modifying their interfaces or making them dependencies of the OS.

Native execution is preferred; users may run containers for dependency compatibility or isolation. No mandatory desktop, Kubernetes, cloud account or external telemetry. The management plane is not in the inference path.

## Installation and administration

Reuse the shared installer for a headless-first bare-metal installation. Detect hardware, select qualified driver packages, expose diagnostics and system-level tuning in SmoothGUI, and let users install and run their chosen inference software normally. Provide CPU fallback, explicit consent for proprietary downloads, recovery boot and rollback. AMD64 first; ARM64 follows actual platform qualification.

Hardware discovery reports CPU ISA/topology, NUMA, PCIe, GPU/accelerator devices, firmware, drivers and memory pools. It supports diagnostics and system policy, not application-level model placement. Optional calibration measures system-level policies without rewriting application configuration.

## Security and operations

Signed packages, least-privilege device access, authenticated system administration, local-only telemetry by default, safe tuning bounds and last-known-good kernel/runtime recovery. Preserve upstream application authentication and configuration responsibilities. Review third-party redistribution rights and source obligations.
