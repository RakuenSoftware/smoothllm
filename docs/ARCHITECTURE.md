# Architecture

SmoothLLM is the bare-metal inference flavor of the Smooth* ecosystem, built on Debian Trixie and the shared SmoothKernel. A qualified operating environment is the base; the local management plane adds web and CLI control for `llama.cpp`, `smooth-radiance`, and `Strata`. Engines run natively through standard ROCm/TheRock, Vulkan, CUDA, and POSIX interfaces, and remain usable without the management plane. See [INFERENCE-PLATFORM.md](INFERENCE-PLATFORM.md) for the managed layer and [SCOPE.md](SCOPE.md) for boundaries and guardrails.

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
        NG --> GW["smoothllm-gateway (:8421)"]
        AD --> HC["smoothllm-hostctl (/run/smoothllm/hostctl.sock)"]
        GW --> APPS["Native Engines (smooth-radiance, llama.cpp, Strata; unmanaged apps)"]
        SD["smoothllm-sleepd (Idle S3 + Pre/Post Hooks)"]
        RT["Pinned Runtimes (ROCm/TheRock, Mesa 26.1.6, CUDA 13.5)"]
        SK["SmoothKernel + TuneD + iommu=pt + udev + N-bank RAM"]
        HW["Bare-Metal Hardware (CPU, GPUs, NVMe, NICs)"]
        APPS --> RT --> SK --> HW
        HC -. "allowlisted systemctl, tuned, network, apt, dpm" .-> SK
        AD -. "model lifecycle, deployment scheduling, placement" .-> APPS
        SD -. "arm WoL, stop/start GPU service, re-apply TuneD" .-> SK
    end
    C1 --> WP
    C2 --> WP
    WP -->|"WoL MagicPacket if asleep + TCP relay"| NG
    WP -->|"WoL MagicPacket if asleep + TCP relay"| APPS
```

## Ecosystem responsibilities

As of 2026-12-20, six repositories divide the work:

- **[SmoothKernel](https://github.com/RakuenSoftware/smoothkernel):** Builds the shared kernel per architecture (`7.2.15` production, `VARIANT=` experimental builds for `7.4-rc6` and compiler/scheduler A/B), OpenZFS, DKMS headers, and signing.
- **[smoothiso](https://github.com/RakuenSoftware/smoothiso):** Builds the hybrid BIOS/UEFI Debian installer ISO. SmoothLLM supplies `iso/product.env` and hooks (`embed.sh`, `packages.sh`, `configure.sh`, `firstboot.sh`).
- **[smoothapt](https://github.com/RakuenSoftware/smoothapt):** Publishes attested GitHub releases at `updates.rakuensoftware.com/public`. Kernels live in `common`; SmoothLLM and `smooth-radiance` packages live in `smoothllm`.
- **[SmoothGUI](https://github.com/RakuenSoftware/smoothgui):** Provides the `@rakuensoftware/smoothgui` (`0.13.0`) React/TypeScript component library and installer frontend. SmoothNAS and SmoothRouter are the ecosystem design references ([GUI-DESIGN.md](GUI-DESIGN.md)).
- **[smooth-radiance](https://github.com/RakuenSoftware/smooth-radiance):** Maintains Rakuen's bare-metal AMD Radiance engine (`2.11.0.31`), with fused RDNA3 kernels, native `/v1/native/banks` for Aimee Native, and `--load-workers`, packaged directly into `smoothapt`.
- **SmoothLLM (this repository):** Owns tuple manifests, APT pinning, udev rules, TuneD profiles, diagnostics/benchmark/power/control CLIs, the local admin/hostctl/gateway services, engine adapters (`RadianceAdapter`, `LlamaCppAdapter`, `StrataAdapter`), N-bank host RAM striping (`smoothllm.ram_banks`), installer hooks, and bare-metal qualification.

## Administration surface

`smoothllm-admin` (`src/smoothllm/admin_api.py`) runs unprivileged on `127.0.0.1:8420` behind nginx HTTPS (`packaging/nginx/smoothllm-admin.conf`) and serves the compiled `@rakuensoftware/smoothgui` React bundle (`ui-smoothgui/dist`, with `ui/` as a zero-Node fallback). Privileged system actions run through `smoothllm-hostctl` over `/run/smoothllm/hostctl.sock` with `SO_PEERCRED` peer validation and strict allowlists. Streaming inference traffic flows through the separate unbuffered `smoothllm-gateway` (`127.0.0.1:8421`) or directly to the engine.

- **Diagnostics and topology:** Live CPU ISA, L3 CCX domains, N-bank RAM plan, NUMA, PCIe link widths, GPU sensors, APT policy health, and runtime manifests (`GET /api/v1/diagnostics`, `/inventory`, `/topology`, `/apt`, `/manifest`).
- **Tuples and rollback:** Qualification gate evaluation, hardware recommendation, and last-known-good snapshot planning (`GET /api/v1/tuples`, `/rollback`).
- **Managed inference and Aimee:** Model discovery/import/download, deployment validation with unit-scoped `ram_banks` and TheRock env rendering, scheduling, Aimee Native bridge management, and benchmark execution (`smoothllm-ctl` mirrors every web workflow).
- **System policy:** TuneD profile switching, static/DHCP `systemd-networkd` interface configuration, AMD GPU DPM policy, and Wake-on-LAN / `smoothllm-sleepd` management (`POST /api/v1/profiles/select`, `/network/configure`, `/power/*`).

Every admin operation maps to a stdlib Python CLI (`smoothllm-ctl`, `smoothllm-diag`, `smoothllm-bench`, `smoothllm-power`, `smoothllm-wake`) so headless operators never need a browser.

## Managed inference design

The management plane persists desired state in SQLite WAL (`/var/lib/smoothllm/state.db`) separately from observed systemd and process state. Engine execution and internal token scheduling remain inside each engine with zero per-token dependency on `smoothllm-admin`.

- **[INFERENCE-PLATFORM.md](INFERENCE-PLATFORM.md):** Engine scope, adapter contracts, native packaging, scheduling, resource/model management, security, and tests.
- **[GUI-DESIGN.md](GUI-DESIGN.md):** SmoothGUI alignment with SmoothNAS and SmoothRouter.
- **[HETEROGENEOUS-AMD.md](HETEROGENEOUS-AMD.md):** Native `gfx906`/`gfx1100` TheRock runtime, Radiance mixed-device execution, and per-device memory budgets.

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
