# Roadmap

Hardware ordering follows what we can physically qualify. A vendor moves earlier only when physical hardware and a test runner exist.

## Hardware order

1. **Dedicated AMD reference host (`.252`, qualified):** Threadripper 3970X (32C/64T, `x86-64-v3`), 256 GiB DDR4 (NPS1), 2x RX 7900 XTX (`gfx1100`, 24 GiB each), 960 GB Intel Optane NVMe. Covers ROCm/HIP, Vulkan/RADV, CPU dispatch, multi-GPU P2P, `iommu=pt`, and S3 power management. Zen 2 lacks branch sampling for AutoFDO/Propeller ([KERNEL-PROFILE-TRAINING](KERNEL-PROFILE-TRAINING.md)), so it is a validation target only for kernel PGO.
2. **Hypervisor LXC test host (`.253`, experimental):** Intel Core i7-14700K (20C/28T, `x86-64-v3` + `avx_vnni`), Intel UHD Graphics 770 (RPL-S), NVIDIA RTX 5080 (GB203, Blackwell `sm_120`, driver `620.70.10`). Runs production Proxmox VE containers, so SmoothLLM testing there stays inside temporary LXCs without rebooting the host.
3. **Next bare-metal targets:** Dedicated RTX 5080 bare-metal host for signed Secure Boot `nvidia-kernel-open-dkms`, Intel Arc A770/B580 or Core Ultra for bare-metal Xe/ANV and SYCL/Level Zero, and a Zen 4/5 or Ryzen AI Max (`gfx1151`, UMA) host for kernel PGO and unified-memory qualification.

## Milestone status (as of 2026-12-20)

| Milestone | Scope | Status |
|---|---|---|
| `0.1` | Headless `smoothiso` image, WoL + S3 auto-sleep (`smoothllm-sleepd`) + wake proxy (`smoothllm-wake`), pinned ROCm 10.2 + Mesa 26.1.6 + CPU on `gfx1100`, diagnostics CLI | **Qualified** ([results](BENCHMARK-RESULTS-0.1.md)): `18/18` gate pass on dual RX 7900 XTX; `+43.24%` HIP `tg128` over Debian 13; S3 + WoL + LKG rollback verified |
| `0.2` | Controlled OS benchmark suite, runtime manifests, `smoothllm` APT suite in `smoothapt`, local admin API | **Qualified** ([results](BENCHMARK-RESULTS-0.1.md)): Debian 13 vs. SmoothKernel baseline published; upstream `vLLM 0.35.0` (`tp=2`) qualified; `smoothllm` suite merged in `smoothapt` PR #12 |
| `0.3` | Shared kernel experiments, TuneD profiles, NVIDIA RTX 5080 CUDA `13.5` | **AMD/Kernel/TuneD complete; RTX 5080 LXC-verified:** BORE isolated (`+1.95%` Vulkan `tg128`), `iommu=pt` (`+6.8% to +9.4%` Radiance `tp=2`), `force_latency=10` (`-6.3%` `c=8` TTFT), `DPM=auto + COMPUTE` (`680.4 tok/s`), experimental Linux `7.4-rc6` + BORE + ThinLTO (`686.7 tok/s`), RTX 5080 CUDA `13.5.79` verified in PVE LXC (`935.51 t/s` `tg128`). Bare-metal RTX 5080 boot + Secure Boot DKMS remain |
| `0.4` | Userspace ISA dispatch (`glibc-hwcaps` / `GGML_BACKEND_DL`), SmoothGUI admin UI, Intel GPU qualification | **SmoothGUI, DPM controls & schema-v2 harness complete; Intel iGPU LXC-verified:** Compiled `@rakuensoftware/smoothgui` (`0.13.0`) live on `.252` with AMD GPU DPM policy (`compute_auto` / opt-in `layer_split_high`) and per-GPU PCI BDF telemetry; wake proxy streaming/burst fixes, schema-v2 serving/open-loop harness, lightweight `smoothllm-sleepd` probe (54x faster), and `.252` verification complete (`709.7 tok/s` Radiance `c=8`, `92.03 t/s` Vulkan `layer_split_high`, 3-way placement & 90 s mixed-context endurance pass; see [PERFORMANCE-PLAN](PERFORMANCE-PLAN.md#6-execution-status-and-verified-results-2026-12-12)); `GGML_BACKEND_DL` and Intel UHD 770 Mesa `26.1.6` ANV Vulkan verified in PVE LXC. Bare-metal Intel boot and SYCL/Level Zero remain |
| `0.5` | TheRock default ROCm, `smooth-radiance` via `smoothapt`, N-bank RAM striping, Linux `7.4` final promotion, multi-OS baselines | **In progress:** TheRock (`0.5-amd-therock.json`) is the default AMD ROCm runtime; `smooth-radiance 2.11.0.31` is published in `smoothapt` (`public/smoothllm`) and validated with `aimee-native-radiance` on `.252`; configurable 16-bank host RAM striping (`smoothllm.ram_banks`) is merged across all three adapters (**86.06 GB/s** NTA read / **87.22 GB/s** NT copy on `.252` vs. **70.13 GB/s** close-packed); `7.4-rc6` experimental lane merged in `smoothkernel`. Awaiting Linux `7.4` final, Ubuntu/CachyOS `compare-os` baselines, and end-to-end ISO VM SSH verification |
| `1.0` | Qualified distribution | Published multi-vendor support matrix, signed reproducible releases, regression gates, and tested recovery |

## Next work

1. **First-boot SSH verification of the installed ISO VM:** Unattended KVM install of `smoothllm-0.2.66-amd64.iso` (`smoothiso.disks=/dev/sda`) completed cleanly from scratch in **143.8 s** on `.253`; follow up by booting the installed disk with an `SSH-2.0-` banner wait to verify `firstboot.sh`, LKG snapshot creation, and `smoothllm-admin` inside the guest. (`smoothapt` `public/smoothllm` is now **live** at `https://updates.rakuensoftware.com/public/dists/smoothllm/InRelease` with all 6 Sigstore-attested packages at `0.2.68` after deploying the suite to `ct252` and raising `ct252` RAM to `4 GiB` for ISO `cosign` verification.)
2. **Multi-OS controlled baseline (`compare-os`):** Run matched bare-metal comparisons against Ubuntu 24.04 LTS and CachyOS on `.252` using the [BENCHMARKS.md](BENCHMARKS.md) protocol.
3. **Linux `7.4` final promotion:** Once Linux `7.4` final ships, replace the experimental `cachyos-7.4-rc6` lane in `smoothkernel` with `cachyos-7.4.0`, run full cross-flavor checks (SmoothNAS, SmoothRouter, SmoothHTPC, SmoothDesktop), and promote `0.1-gfx1100.json`.
4. **Bare-metal NVIDIA and Intel qualification:** Move `0.3-rtx5080-cuda.json` and `0.4-intel-sycl-vulkan.json` from `experimental` to `qualified` once bare-metal SmoothKernel boot, signed Secure Boot DKMS, and Intel SYCL/Level Zero pass.

## Managed inference and ecosystem GUI roadmap (accepted direction, 2026-12-17)

This is a new product workstream alongside, not a renumbering or replacement of, the qualified OS milestones above. The existing OS deliverables, pending baseline/installer/kernel/hardware tasks and promotion gates remain in force. See [managed inference platform](INFERENCE-PLATFORM.md), [GUI modernization and ecosystem design](GUI-DESIGN.md), [heterogeneous AMD inference](HETEROGENEOUS-AMD.md), the completed [M0 source/engine/Aimee audit](M0-AUDIT.md), [M0 GUI audit](M0-GUI-AUDIT.md), and [ADRs](adr/README.md) for architectural decisions, requirements and test plans.

**Scope:** one native, pre-built, web-managed appliance for llama.cpp (general compatibility), Radiance (AMD-specific performance, including mixed AMD GPU development) and Strata (optimized inference, especially NVIDIA and memory-constrained MoE), with [Aimee](https://github.com/RakuenSoftware/aimee) and `aimee-native` installed as first-class citizens and enabled via a single default-on checkbox on supported models ([ADR-0007](adr/0007-aimee-and-aimee-native-integration.md)). All three engines are P0. Infernix is dropped; additional engines are out of scope for first-class management now. Retain existing vLLM qualification and unmanaged engine operation. No mandatory containers, cloud services or manual model preparation. SmoothNAS and SmoothRouter provide the design reference for the entire existing SmoothLLM GUI; reuse and improve the shared SmoothGUI foundation for one ecosystem-wide look and feel.

**Single-pane requirement:** model discovery/import/download/preparation, deployment creation, placement, scheduling (queue, priorities, autostart, time windows where enabled), per-device resource reservations, concurrent multi-model operation, start/stop/drain/health, API access, monitoring, benchmarks, package/service updates and recovery must be available from the SmoothLLM web GUI. The existing CLI/API remain supported alternatives; the user must never require the CLI to finish a normal managed workflow.

### Managed platform milestones

Indicative planning envelope: 24 weeks for a focused effort with parallel workstreams; weeks are relative to implementation start, not a release promise. Re-estimate after M0, native package/adapter audit and first MI50 tests. M0 gate is required before major visual changes, not a blocker for independent engine/runtime work. Milestones describe exit gates, not claimed implementation status.

| Milestone | Indicative window | Deliverable / acceptance gate |
|---|---|---|
| M0: Review and design | **Completed (2026-12-17)** | Source, API, packaging, upstream engine (`llama.cpp v1.2.0`, `Radiance 2.10.1`, `Strata v0.2.33`), Aimee/`aimee-native`, and ROCm/TheRock audit complete ([M0-AUDIT](M0-AUDIT.md)); cross-product SmoothGUI audit + 17 synthetic-fixture screenshots complete ([M0-GUI-AUDIT](M0-GUI-AUDIT.md)); [ADR-0001](adr/0001-management-daemon-state-and-auth.md) through [ADR-0007](adr/0007-aimee-and-aimee-native-integration.md) accepted. |
| M1: Native foundation | **Completed (2026-12-20)** | Pinned, signed SmoothAPT builds of `llama.cpp`, `smooth-radiance` (`2.11.0.31`), `Strata`, and TheRock default ROCm runtime; `smoothllm-diag inventory` and `smoothllm.ram_banks` (default 16 banks, CCX-spread); installation, smoke, and rollback checks passing. |
| M2: Managed inference | **Shipped in software** | `smoothllm-admin`, `smoothllm-hostctl`, `smoothllm-gateway`, `smoothllm-ctl`, SQLite WAL state, systemd lifecycle, and all three engine adapters (`RadianceAdapter`, `LlamaCppAdapter`, `StrataAdapter`) wired with `ram_banks` and Aimee Native (`aimee-native-radiance` live on `.252`). |
| M3: Model lifecycle | **Shipped in software** | Shared artifact store, Hugging Face discovery, local import, resumable downloads, native format preparation, space preview, cancellation, and artifact reclamation. |
| M4: Scheduling and shared resources | **Shipped in software** | Per-device PCI BDF memory reservations, priority queues, mutual-exclusion groups, IANA-timezone schedules, runtime reconciliation, and `smoothllm-sleepd` / wake integration. |
| M5: Heterogeneous AMD | W2 to W18 (parallel) | Native `gfx906` and `gfx1100` TheRock runtime shipped (`0.5-amd-therock.json`); awaiting physical MI50 arrival for 2x XTX + 1x MI50 joint execution proof (target Qwen4 35B Q8 with six 512K Q8 slots and ~1 GiB overhead/GPU). |
| M6: Benchmark-driven selection | W16 to W22 | Managed-engine harness (`0.5-managed-engines.json`) and `measured` vs. `no_measured_data` recommendation API shipped; physical multi-engine benchmark runs remain. |
| M7: Production release | W20 to W24 | Auth/security, signed reproducible upgrades/rollback, CI and physical qualification, 24-hour soak, regression/visual/accessibility tests, and full operator documentation. Promote only passing packages and tuples. |

### M1 implementation notes

The read-only `smoothllm-diag inventory` command and `GET /api/v1/inventory` (under the existing admin API auth policy) emit a JSON snapshot of PCI display/accelerator devices keyed by PCI bus address and host RAM. It correlates AMD KFD architecture targets and sysfs VRAM counters, augments NVIDIA devices with UUID, compute capability and framebuffer telemetry when the system `nvidia-smi` query succeeds, and labels the reference Intel UHD 770 PCI ID as `rpl-s` without inferring VRAM or runtime support. Unavailable fields are `null`; detection alone does not establish backend support, memory admission, or qualification. Intel driver-backed telemetry, adapter integration, and verification on reference hosts remain follow-up work.

### Implementation workstreams and dependencies

- **Platform/packaging (P0):** audit existing Debian/smoothapt build flow, engine source and third-party licenses; package all three native engines and integrate exact runtime tuples; preserve independent application use. Coordinate SmoothKernel/smoothapt, pin versions, APT closure, CI attestations and rollback.
- **Management/API (P0):** extend rather than replace the existing admin service/API/CLI; engine registry and versioned capability contracts, per-instance lifecycle/health, persisted jobs/artifacts/deployments, safe host actions, migration and power management. Review API schemas and mocks before frontend implementation.
- **GUI/UX modernization (P0):** W1–3 inventory and design references; W2–7 shared primitives/chrome; W5–13 migrate existing pages; W5–15 managed engines, deployment and model flows; W9–18 resource and scheduling views; W12–20 benchmarks; W8–24 continual usability refinement, visual regression/accessibility and operator tests. Use the existing shared SmoothGUI repository for generic changes so they can be released independently to all three products. No product-specific restyling of generic components.
- **AMD performance (P0):** audit Radiance, native TheRock gfx906/gfx1100, physical peer transfer and kernel validation, asymmetric allocation, EP3 proof, asynchronous dispatch and profiling, context/quality/throughput and multi-model tests, upstream patches. Software checks may precede arrival of the first MI50, but mixed validation requires it.
- **Benchmark and intelligent placement (P1 for adaptive optimization; basic deployment planning/scheduling P0):** extend existing benchmark suite from W3 through release, supply matched configurations and evidence gates; auto-selection and adaptive expert placement after basic admission and measured profiles, not before.
- **Release/security (P0):** incremental signed package installs, API schema/CLI and UI tests on each PR, upgrade/rollback and long-duration physical tests; final hardening includes native NVIDIA qualification on the available hardware as an independent track, not contingent on mixed AMD.

### Upcoming hardware decision gates

The first 32 GiB MI50 is ordered as a proof-of-concept addition to the current dual-7900-XTX reference host (80 GiB total). A second MI50 (112 GiB) is conditional on successful mixed execution, validated performance and capacity. The 144/176 GiB configurations are possible later expansions, not committed purchases. See the [heterogeneous AMD plan](HETEROGENEOUS-AMD.md#5-gono-go-validation-for-buying-additional-mi50s) for matched baselines, approximate memory budgets, acceptance criteria and Qwen Air planning. The current native NVIDIA and Intel hardware order above remains in place for general compute qualification.

### Exit criteria

- Existing qualified OS/runtime tuples, benchmark methodology, direct engine access, headless operations, power/wake/network and rollback behavior preserved.
- All three accepted engines installable, upgradable, manageable and benchmarkable without shell commands in one Secure web interface. Full model deployment and scheduling lifecycle (including multi-model conflict/priority controls) works from the GUI.
- Existing SmoothLLM GUI shares visual appearance and interactive patterns with SmoothNAS and SmoothRouter through shared SmoothGUI components; cross-product review, visual regression, responsive and accessibility checks pass.
- Hardware support claims, per-device budgets, measured performance and numerical quality backed by the pinned artifacts, actual reference workload and physical qualification tier. No promotion on compilation or simulated tests alone.

## Deferred items

- **Secure Boot signing:** Release signing keys and `smooth-secureboot` integration are not yet wired into CI ([BUILD-PACKAGING-RESEARCH](BUILD-PACKAGING-RESEARCH.md)).
- **BTF and `sched_ext`:** Evaluated in Milestone 0.3 and kept disabled in production SmoothKernel. BORE (`sched_bore=1`) already delivers the measured `+1.95%` Vulkan scheduling gain without BTF or BPF LSM overhead.
- **Intel hybrid P-core vs. E-core scheduling (settled 2026-12-12):** Controlled A/B on `.253` (i7-14700K, `gemma-4-E4B-it-Q6_K.gguf`) showed unpinned `-t 16` (`212.96 t/s` `pp128`, `8.95 t/s` `tg64`) beats static P-core `taskset` pinning (`147.32 t/s` `pp128`, `8.59 t/s` `tg64`) by **+44.6%**, while `-t 20`/`28` regresses both. Do not force P-core affinity; cap `-t` at 8–16 and let Linux 7.x's hybrid scheduler place threads ([PERFORMANCE-PLAN](PERFORMANCE-PLAN.md#6-execution-status-and-verified-results-2026-12-12)).

## Open decisions

Driver pin cadence, hardware CI runner ownership, whether `smoothapt` adds a dedicated `smoothllm-kernel` channel, and whether `smoothllm-admin` ever merges with SmoothNAS `tierd`.
