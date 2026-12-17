# Architecture Decision Records (ADRs)

Foundational architectural decisions produced during Milestone 0 (`M0`) of the SmoothLLM managed inference and ecosystem GUI roadmap ([ROADMAP.md](../ROADMAP.md), [M0-AUDIT.md](../M0-AUDIT.md), [M0-GUI-AUDIT.md](../M0-GUI-AUDIT.md)).

| ADR | Title | Status | Scope |
|---|---|---|---|
| [ADR-0001](0001-management-daemon-state-and-auth.md) | Management Daemon Boundary, Durable SQLite State, and Auth/Security | Accepted | `smoothllm-admin`, privilege separation, SQLite schema, nginx streaming, session + Bearer auth |
| [ADR-0002](0002-engine-adapter-capability-contract.md) | Versioned Engine Adapter and Capability Contract | Accepted | `llama.cpp`, `Radiance`, and `Strata` adapter interface, qualification tiers, `aimee-native` hooks, Radiance migration |
| [ADR-0003](0003-native-engine-packaging-and-runtimes.md) | Native Engine Packaging, UI Bundle Split, and Runtime Isolation | Accepted | SmoothAPT Debian packages, `smoothllm-ui` vs. `ui-fallback`, Aimee/`aimee-native` packages, ROCm 10.2 / TheRock / CUDA / Vulkan |
| [ADR-0004](0004-scheduling-resource-planning-and-power.md) | Single-Host Scheduling, Resource Planning, and Sleep/Wake Integration | Accepted | Cooperative admission control, per-device VRAM planner, state machines, `smoothllm-sleepd` / `smoothllm-wake` |
| [ADR-0005](0005-smoothgui-ecosystem-alignment.md) | SmoothGUI Ecosystem Alignment and Frontend Architecture | Accepted | `0.13.0+` blue-slate standard, `AppShell` migration, upstream primitives, per-view queries |
| [ADR-0006](0006-heterogeneous-amd-radiance-qualification.md) | Heterogeneous AMD (`gfx1100` + `gfx906`) Runtime and Radiance Strategy | Accepted | Isolated TheRock `gfx906` runtime, per-rank plugin selection, `TP=2 + EP=3`, MI50 go/no-go gates |
| [ADR-0007](0007-aimee-and-aimee-native-integration.md) | First-Class Aimee Installation and Default-On `aimee-native` Model Integration | Accepted | First-class Aimee Server + thin CLI install, mTLS authority boundary, default-on `aimee-native` checkbox across all 6 supported models & 3 engines |
