# Architecture

Status: proposed distribution design. Boundaries and non-goals: [SCOPE](SCOPE.md).

SmoothLLM is the LLM-focused flavor of the Smooth* ecosystem, based on Debian Trixie and the shared SmoothKernel. Its product is the operating environment, not an inference service. Existing applications run through their normal interfaces with no SmoothLLM-specific integration.

```mermaid
flowchart TD
 A[Unmodified inference applications] --> B[Native compute runtimes and optimized userspace]
 B --> C[SmoothKernel and system tuning]
 C --> D[Bare-metal hardware]
 G[SmoothLLM admin service + UI built on SmoothGUI] --> E[Distribution configuration and diagnostics]
 E --> B
 E --> C
```

## Responsibilities

Repositories and their roles as of 2026-12-06:

- **[SmoothKernel](https://github.com/RakuenSoftware/smoothkernel):** shared kernel builds (BORE and other scheduler work, memory and device support), OpenZFS, DKMS header handling and signing. Experimental kernel variants for SmoothLLM A/B work use its `VARIANT` build mode.
- **[smoothiso](https://github.com/RakuenSoftware/smoothiso):** the generic Debian installer ISO builder. A product wrapper sets `PRODUCT_NAME`/`PRODUCT_ID`, embeds a SmoothGUI installer frontend and supplies hooks (`embed.sh`, `packages.sh`, `configure.sh`), as SmoothNAS does in its `iso/` directory.
- **[smoothapt](https://github.com/RakuenSoftware/smoothapt):** the APT archive at `updates.rakuensoftware.com`. It ingests each project's attested GitHub releases unmodified. Kernels live in the shared `common` suite, and each product has its own suite (`smoothnas`, `smoothrouter`).
- **[SmoothGUI](https://github.com/RakuenSoftware/smoothgui):** a shared React/TypeScript *component library* (`@rakuensoftware/smoothgui`) plus the installer frontend. It is not an administration application, and there is no ready-made admin integration contract to plug into.
- **SmoothLLM (this project):** flavor packages, native compute stack qualification, optimized userspace, TuneD profiles and system defaults, hardware diagnostics, the installer wrapper, its own APT suite, release testing, and a small administration service with a UI.

## Administration

SmoothNAS shows the established pattern. A Go service (`tierd`) owns system state and exposes an API, and a separate web app (`tierd-ui`) is built on `@rakuensoftware/smoothgui`, served by nginx and installed by the product's ISO hooks. SmoothLLM needs its own equivalent, which is new work. Its first scope is deliberately narrow:

- read-only hardware and driver diagnostics (CPU ISA/topology, NUMA, PCIe, GPUs, firmware, driver/runtime tuple, memory pools);
- choosing among packaged TuneD profiles;
- kernel and runtime tuple status, with rollback to the last known-good tuple;
- export of benchmark manifests and raw results.

It does not start, stop or configure inference applications. Milestone 0.1 can ship headless with a CLI for the same functions, and the UI can follow once the service API is stable. Whether the service should share code with `tierd` is an open decision.

## Relation to the SmoothNAS inference plugins

`smoothnas-plugin-llama-cpp` and `smoothnas-plugin-vllm` already run inference *on SmoothNAS* as managed containers with GPU passthrough. SmoothLLM is a different product: a bare-metal host where applications run natively and the OS itself is the product. Qualification results (driver/runtime tuples, gfx targets) should still be shared both ways, and the plugins are a useful early consumer of SmoothLLM's ROCm packaging.

## Kernel tracking

One shared kernel per architecture is the default. Flavor-specific policy belongs in packages, sysctls, udev and service configuration ([SCOPE](SCOPE.md#kernel-boundary)).

smoothapt publishes every SmoothKernel `release.yml` release into `common`, including prereleases from each push to `main`, and the `linux-image-smoothkernel` metapackage follows the newest build. That suits SmoothNAS's rolling model but conflicts with SmoothLLM's qualified-tuple model. **Open decision:** either pin SmoothLLM hosts to qualified kernel builds (APT pinning to exact versions, advanced by the SmoothLLM release process), or add a qualified kernel channel to smoothapt. Until then, SmoothLLM images must not install the metapackage unpinned.

## Installation

Headless-first bare-metal installation through a smoothiso wrapper. Detect hardware, select qualified driver packages, ask explicit consent before proprietary downloads, and provide CPU fallback, recovery boot and rollback. Users install their inference software normally. AMD64 first. ARM64 follows actual platform qualification.

Hardware discovery serves diagnostics and system policy, not application-level model placement. Optional calibration measures system-level policies without rewriting application configuration.

## Security and operations

Signed packages, least-privilege device access (`/dev/kfd`, `/dev/dri/renderD*`, NVIDIA and Level Zero nodes), authenticated administration, local-only telemetry by default, bounded tuning and last-known-good kernel/runtime recovery. Upstream applications keep their own authentication and configuration. Review third-party redistribution rights and source obligations.
