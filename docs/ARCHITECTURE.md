# Architecture

Status: design, not implemented. SmoothLLM is the bare-metal AI inference flavor of the Smooth ecosystem, based on Debian Trixie and the shared [SmoothKernel](https://github.com/RakuenSoftware/smoothkernel). It is not an inference engine, chatbot distribution or mandatory container platform.

## Principles
- Native execution first; containers are an optional compatibility/isolation mechanism, not a prerequisite.
- Optimize measured end-to-end inference performance, latency, capacity and energy efficiency, not synthetic scores alone.
- Treat CPU, RAM, GPU VRAM, accelerators, storage and interconnects as a heterogeneous system, not a single uniform memory pool.
- Preserve one shared kernel per architecture. Flavor differences belong in packages, services, udev, sysctls and tuning profiles.
- Keep the management plane outside the inference data path; minimize idle resource consumption.
- No required cloud account, external telemetry, desktop, Kubernetes, vector database or agent framework.

## Ownership
SmoothKernel owns kernel builds, firmware/Mesa infrastructure, DKMS, signing and shared low-level capabilities. SmoothGUI owns the existing shared web UI; extend it rather than building a second frontend. SmoothLLM owns hardware discovery, calibration, runtime lifecycle, placement, resource orchestration, API and flavor packaging. Reuse shared installer, APT and release infrastructure. Verify the SmoothGUI integration contract before implementing it.

```mermaid
flowchart TD
 GUI[SmoothGUI] --> API[Management API]
 API --> CORE[Hardware-aware orchestrator]
 CORE --> TUNE[Calibration and system tuning]
 CORE --> ENG[Inference engine adapters]
 CLIENT[Inference clients] --> ENG
 ENG --> RT[Native HIP / CUDA / SYCL / Vulkan / CPU]
 TUNE --> K[SmoothKernel]
 RT --> K
 K --> HW[Bare metal]
```

## Proposed components
Names are provisional, not existing packages: smoothllmd (orchestration), smoothllm-probe (topology), smoothllm-tuning (policy), smoothllm-bench (calibration), smoothllm-models (catalog/cache), smoothllm-runtime (versioned runtimes), smoothllm-api (management). Optional cluster and agent integration later. SmoothGUI consumes management APIs for topology, live performance, model residency, calibration, runtime updates/rollback and advanced tuning. Inference endpoints remain directly accessible with appropriate authentication.

Compute devices (CPU, discrete/integrated GPU, NPU and future accelerators) are first-class resources. Each advertises supported numerical formats/operators, model architectures, backend compatibility, memory capacity and measured bandwidth, transfer costs, power/thermal limits and concurrency. Shared memory is accounted for once; cross-device execution requires explicit engine support. Intel GPU support is a 0.1 target; OpenVINO NPU orchestration follows the basic device abstraction. Candidate auxiliary workloads include embeddings and classification, subject to operator and model qualification.

Engine adapters expose capabilities, supported model formats, placement controls, lifecycle, health and metrics. Start with llama.cpp; qualify vLLM/PyTorch, Ollama and other engines independently. Do not promise features an adapter cannot implement. Optional Aimee shared native memory integration, agents and distributed inference are later extensions, not core dependencies.

## Installation
Bootable headless-first ISO, detect hardware, install compatible drivers and runtime, run bounded calibration, expose SmoothGUI and select a model. Provide offline/CPU fallback, explicit consent for downloads and proprietary components, recovery boot and rollback. AMD64 first; ARM64 qualification follows shared platform support, not blanket accelerator compatibility.

## Security and operations
Separate privileged tuning from unprivileged model workers; use least-privilege device access, authenticated management and inference endpoints, resource limits, local-only telemetry by default and signed packages. Verify model/runtime provenance and hashes; avoid executing untrusted model code by default. Keep last known good configurations and expose diagnostics without leaking prompts or secrets.
