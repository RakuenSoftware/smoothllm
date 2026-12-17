# Architecture

SmoothLLM is the bare-metal inference flavor of the Smooth* ecosystem, built on Debian Trixie and the shared SmoothKernel. A qualified operating environment remains the foundation; the accepted product direction also adds local web-managed inference for llama.cpp, Radiance and Strata. Engines run natively through standard ROCm, Vulkan, CUDA, and POSIX interfaces, and remain independently usable. The managed platform is detailed in [INFERENCE-PLATFORM.md](INFERENCE-PLATFORM.md); future features below are planned, not current qualification claims. Boundaries and guardrails live in [SCOPE.md](SCOPE.md).

```mermaid
flowchart TD
    subgraph Clients["LAN Clients"]
        C1["Browser / Operator"]
        C2["Aimee / OpenAI API Client"]
    end
    subgraph Proxy["Always-On Host (LXC 123)"]
        WP["smoothllm-wake proxy (:80, :443, :8000)"]
    end
    subgraph Host["SmoothLLM Bare-Metal Host"]
        NG["nginx HTTPS (:443)"] --> AD["smoothllm-admin (:8420) + SmoothGUI"]
        APPS["Native Engines (Radiance, llama.cpp, Strata planned; unmanaged apps)"]
        SD["smoothllm-sleepd (Idle S3 + Pre/Post Hooks)"]
        RT["Pinned Runtimes (ROCm 10.2, Mesa 26.1.6, CUDA 13.5)"]
        SK["SmoothKernel + TuneD + iommu=pt + udev"]
        HW["Bare-Metal Hardware (CPU, GPUs, NVMe, NICs)"]
        APPS --> RT --> SK --> HW
        AD -. "inspect, configure, rollback" .-> SK
        AD -. "planned: model lifecycle, deployment scheduling, placement" .-> APPS
        SD -. "arm WoL, stop/start GPU service, re-apply TuneD" .-> SK
    end
    C1 --> WP
    C2 --> WP
    WP -->|"WoL MagicPacket if asleep + TCP relay"| NG
    WP -->|"WoL MagicPacket if asleep + TCP relay"| APPS
```

## Ecosystem responsibilities

As of 2026-12-10, five repositories divide the work:

- **[SmoothKernel](https://github.com/RakuenSoftware/smoothkernel):** Builds the shared kernel per architecture (`7.2.15` production, `VARIANT=` experimental builds for `7.4-rc6` and compiler/scheduler A/B), OpenZFS, DKMS headers, and signing.
- **[smoothiso](https://github.com/RakuenSoftware/smoothiso):** Builds the hybrid BIOS/UEFI Debian installer ISO. SmoothLLM supplies `iso/product.env` and hooks (`embed.sh`, `packages.sh`, `configure.sh`, `firstboot.sh`).
- **[smoothapt](https://github.com/RakuenSoftware/smoothapt):** Publishes attested GitHub releases at `updates.rakuensoftware.com/public`. Kernels live in `common`; SmoothLLM packages live in `smoothllm`.
- **[SmoothGUI](https://github.com/RakuenSoftware/smoothgui):** Provides the `@rakuensoftware/smoothgui` (`0.13.0` consumed by existing SmoothLLM UI) React/TypeScript component library and installer frontend. It is the shared source of truth for ecosystem-wide look/feel; use SmoothNAS and SmoothRouter as the authoritative design references ([GUI-DESIGN.md](GUI-DESIGN.md)).
- **SmoothLLM (this repository):** Owns tuple manifests, APT pinning, udev rules, TuneD profiles, diagnostics/benchmark/power CLIs, the local admin service and UI, installer hooks, bare-metal qualification, and the planned managed inference API/engine adapters, scheduler and web workflows.

## Administration surface

`smoothllm-admin` (`src/smoothllm/admin_api.py`) binds to `127.0.0.1:8420` behind nginx HTTPS (`packaging/nginx/smoothllm-admin.conf`) and serves the compiled `@rakuensoftware/smoothgui` React bundle (`ui-smoothgui/dist`, with `ui/` as a zero-Node fallback). All read endpoints require a bearer token when configured; mutations additionally require `--allow-mutations`.

- **Diagnostics and topology:** Live CPU ISA, NUMA, PCIe link widths, GPU sensors, APT policy health, and runtime manifests (`GET /api/v1/diagnostics`, `/topology`, `/apt`, `/manifest`).
- **Tuples and rollback:** Qualification gate evaluation, hardware recommendation, and last-known-good snapshot planning (`GET /api/v1/tuples`, `/rollback`).
- **System policy:** TuneD profile switching, static/DHCP `systemd-networkd` interface configuration, Wake-on-LAN and `smoothllm-sleepd` policy management, and optional Radiance config/service control (`POST /api/v1/profiles/select`, `/network/configure`, `/power/*`, `/radiance/*`).

Every existing admin operation maps to a stdlib Python CLI (`smoothllm-diag`, `smoothllm-bench`, `smoothllm-power`, `smoothllm-wake`) so headless operators never need a browser. The managed deployment/scheduling API must likewise be usable independently of the browser; all normal managed operations must also be available directly in the single web pane.

## Managed inference extension (planned)

Extend the existing admin service and typed API, splitting constrained workers or an optional streaming gateway only where justified. The single SmoothGUI pane will manage model imports/downloads/native conversion, compatibility, deployment profiles and per-device placement, durable jobs, schedules/priority queues, resource admission, multi-model residency, engine package lifecycle, telemetry, benchmarks and recovery. No separate frontend for each engine; unmanaged direct inference remains supported. Use systemd lifecycle supervision, persist desired and observed state separately, and integrate the scheduler with existing sleep/wake readiness. Engine execution and its internal scheduler remain vendor/engine-specific; do not add a per-token management dependency.

- [INFERENCE-PLATFORM.md](INFERENCE-PLATFORM.md): engine scope, adapter contracts, native packaging, scheduling, resource/model management, security and tests.
- [GUI-DESIGN.md](GUI-DESIGN.md): modernization of existing SmoothLLM pages with shared SmoothGUI look/feel from SmoothNAS and SmoothRouter.
- [HETEROGENEOUS-AMD.md](HETEROGENEOUS-AMD.md): native gfx906/gfx1100 runtime and Radiance execution qualification, arbitrary device counts and per-device memory budgets.

## Relation to SmoothNAS inference plugins

`smoothnas-plugin-llama-cpp` and `smoothnas-plugin-vllm` run inference inside managed containers on SmoothNAS with GPU passthrough. SmoothLLM targets dedicated bare-metal hosts where the OS itself is tuned and qualified for native execution. Driver/runtime tuples and ROCm packaging findings still flow between both projects.

## Kernel tracking policy

`smoothapt` publishes every SmoothKernel `release.yml` build into `common`, and the unversioned `linux-image-smoothkernel` metapackage tracks the latest release. That rolling model fits SmoothNAS, but it breaks SmoothLLM's qualified-tuple guarantee.

SmoothLLM blocks unversioned kernel metapackages (`Pin-Priority: -1` in `packaging/apt/90-smoothllm-pins.pref`) and pins hosts to exact qualified kernel versions (`linux-image-7.2.15-93-smoothkernel`). Whether `smoothapt` should later add a dedicated `smoothllm-kernel` promotion channel remains an open decision.

## Installation and recovery

The `smoothiso` wrapper performs unattended bare-metal Debian Trixie installation on AMD64 (ARM64 follows physical qualification). During `configure.sh` and `firstboot.sh`, the installer enables `iommu=pt`, configures `smoothllm-admin` with `--allow-mutations`, activates `smoothllm-performance`, upgrades Mesa and firmware from `trixie-backports`, and records a last-known-good snapshot for `grub-reboot` recovery.

## Security and operational hygiene

- **Signed packages only:** Bundled APT keyrings verify Debian, `smoothapt`, AMD ROCm, and opt-in NVIDIA CUDA repositories.
- **Least-privilege device nodes:** `70-smoothllm-compute.rules` scopes `/dev/kfd` and `/dev/dri/renderD*` to the `render` group.
- **Local-only admin binding:** `smoothllm-admin` binds `127.0.0.1` and relies on nginx TLS for LAN access.
- **Reversible tuning:** Every TuneD profile, sysctl, and kernel update records a rollback path before activation.
