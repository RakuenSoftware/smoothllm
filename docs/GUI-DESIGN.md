# SmoothGUI: ecosystem design convergence and SmoothLLM UX roadmap

Status: product requirement and planned implementation (2026-12-17). The three products must have a recognizable common look, feel and interaction model. SmoothNAS and SmoothRouter are the design references, not competing examples to be rewritten around a new SmoothLLM identity. SmoothLLM extends the shared ecosystem design language with inference-specific functionality. See [managed inference platform](INFERENCE-PLATFORM.md), [roadmap](ROADMAP.md), the completed [M0 GUI audit](M0-GUI-AUDIT.md) (17 reference screenshots and migration matrix), [ADR-0005](adr/0005-smoothgui-ecosystem-alignment.md), and [ADR-0007](adr/0007-aimee-and-aimee-native-integration.md).

## 1. Repository-grounded starting point

The existing shared frontend foundation is already [SmoothGUI](https://github.com/RakuenSoftware/smoothgui), so do not create an independent design system or component repository. Reviewed source entry points:

| Product/source | Observed integration |
|---|---|
| SmoothLLM: `ui-smoothgui/package.json`, `src/App.tsx`, `src/smoothgui.css`, `src/api.ts` (under ui-smoothgui) | React/TypeScript/Vite, vendored @rakuensoftware/smoothgui 0.13.0; shared style imports and some components (Badge, Disclosure, PageHeader, Switch, ThemeToggle), but custom sidebar/header, local route state, bearer-token input in chrome, manually styled cards/forms and a centralized refresh. Current routes: Dashboard, Radiance, Network, Power & WoL, Tuples & Gate, TuneD Profiles, Diagnostics. |
| SmoothNAS: `tierd-ui/src/components/Layout/Layout.tsx`, `tierd-ui/src/App.tsx` | Shared AppShell with grouped navigation, localized labels, alerts, user menu and confirmation dialogs; protected routed pages, login, toast and language handling. |
| SmoothRouter: `routerd-ui/src/App.tsx` | Shared AppShell, grouped routed navigation, authentication/login, alerts, theme toggle, user menu, translations and toast providers. |
| SmoothGUI: `src/lib/components`, `package.json` | Existing AppShell, PageHeader, Panel, DataTable, Field, EmptyState, ConfirmDialog, Drawer/Modal, Badge, Tabs, ThemeToggle, AlertsButton, LoginPage and other common primitives; shared styling and versioned package exports. |

These observations are from repository source, not a rendered cross-product visual audit or UX test. The existing packaged library version and upstream source version may differ; reconcile installed vendor artifacts, release tags, exports and lockfiles rather than assuming main equals the package. Inspect each actual rendered UI in supported themes/sizes, including existing app-specific overrides, before choosing exact tokens or layout changes.

## 2. Milestone Zero: establish the ecosystem standard

Before substantial new frontend implementation, complete a cross-product design review:

1. Inventory all existing UI routes, common components, theme tokens, layouts, iconography, interactions, forms, settings, page density, dashboards, feedback, authentication, operation tracking and responsive behavior in SmoothNAS, SmoothRouter and SmoothLLM.
2. Capture reference screenshots of representative pages (login, dashboard, list/detail, create/edit, settings, confirmation/error, long-running task) in both light and dark modes, at common desktop/mobile breakpoints. Record component versions. Use fixtures with no sensitive host data in shared tests/docs.
3. Identify divergences between the two design references and agree canonical patterns based on the stronger existing implementation. Do not select an arbitrary new font/palette/icon scheme, recreate mockups from discussion, or introduce a competing SmoothLLM shell. Record in an ecosystem design/UX specification in the shared SmoothGUI project (linked from all products as adopted).
4. Prioritize reuse of existing shared implementations. When truly reusable primitives are missing, add versioned components, token improvements, examples and regression tests in SmoothGUI first. Keep inference-specific pages and data adapters in SmoothLLM. Avoid copying another product's API/auth backend, business logic or secrets merely to replicate its appearance.
5. Produce a migration matrix per existing SmoothLLM page, including preserved workflows, API bindings, component replacements, visual references, tests and compatibility/fallback requirements.

The canonical design language governs visual identity, logo placement/naming, typography, spacing and information density, theme palette and semantic colors, icons, app chrome, navigation, headers, panels/tables, metric displays, labels, fields, buttons, dialogs, validation, status/alerts, progress, keyboard/focus behavior and responsive breakpoints. Products differ in domain-specific functionality, not in how operators interact with the platform.

## 3. Shared foundation and modernization requirements

Replace SmoothLLM's custom application chrome with the shared AppShell and align protected routing, page headers, grouped sidebar, collapsible/mobile navigation, top bar, theme switch, user/alert controls, toasts and login presentation with the approved SmoothNAS/Router patterns. Preserve product identity as a title/logo and domain-specific pages. Keep authorization server-side; align interaction patterns without requiring a common identity server. Existing bearer-auth automation remains compatible; browser session/prompt behavior must be secure and coherent with chosen login flow.

Move repeated generic styling/components from product CSS into SmoothGUI only where needed; use shared semantic tokens instead of ad hoc colors, spacing and typography. Shared reusable patterns should cover:

- Application shell, responsive navigation and accessible page headings/actions.
- Consistent cards/panels, dense data tables with useful sort/filter/search/pagination, live status and key-value displays.
- Accessible form fields, validation errors, explanations for disabled choices, conditional/progressive disclosure and advanced settings.
- Operation center, background jobs/progress, toasts and persistent alerts, success/error feedback with safe retry and cancel.
- Confirmations/destructive-action safeguards, dialogs/drawers, log viewer, empty/loading/error states and stale-data indicators.
- Shared charts/telemetry primitives, accessible legends/units, resource/power usage and alerts. Add GPU-specific allocation/topology views in SmoothLLM with shared visual primitives.

Generic improvements should flow upstream to SmoothGUI and become available to all three products, subject to independently tested, versioned releases. SmoothNAS and SmoothRouter should not be forced into unrelated feature changes, and no global migration of their backend contracts is required. Align generic system administration patterns (networking, updates, users, services, logs, hardware, settings) where responsibilities match. Do not introduce redundant cloud/backend dependencies or a mandatory shared web server among products; the single pane is local to each appliance.

Refactor the monolithic frontend incrementally into routed feature pages, shared hooks/components and typed API services. Replace broad synchronous refresh coupling with per-view queries, incremental telemetry and independent error boundaries. Preserve incomplete forms across background updates; display connection, auth/read-only and mutation guard states. Render no fake telemetry or controls that are not wired to the API. Maintain the existing zero-Node recovery UI as a clearly scoped fallback for essential host operations; it is not a second primary inference management portal.

## 4. Single-pane information architecture (proposed, reconcile with reference products)

The normal operator experience is one authenticated SmoothLLM web application at the existing nginx front door. No separate engine UIs, external CLI-only lifecycle steps, or launching a second management interface to finish a task.

| Area | Primary workflows |
|---|---|
| Overview / Dashboard | System health, active/queued deployments, utilization, capacity, jobs and alerts; direct links to resolve problems |
| Models | Discover, download/import, inspect model metadata and compatibility, conversion/quantization, artifacts/space, cleanup |
| Deployments | Create/validate/configure/clone, resource preview, placement, start/stop/drain/restart, endpoint, logs and health |
| Scheduling & resources | GPU/RAM reservations, queue and priorities, schedule windows/autostart/on-demand, admission/conflicts, simultaneous models, live allocation and contention |
| Engines | Install/update/rollback llama.cpp, Radiance and Strata, compatibility, runtime and versions; advanced engine settings through deployment editor |
| Aimee & Native (`/aimee`) | Local Aimee Server health or remote host mTLS enrollment, active `aimee-native` bridges, supported-model registry, and single default-on `Enable Aimee Native` checkbox during model install/deployment ([ADR-0007](adr/0007-aimee-and-aimee-native-integration.md)) |
| Benchmarks | Calibrate hardware, compare engines/configurations, run workloads with progress, raw results and history |
| API access | Endpoint aliases, key lifecycle, supported protocols and a test request; direct engine endpoints remain available when configured |
| Hardware | Devices/topology, per-GPU VRAM, memory tiers, CPU/RAM, PCIe/NUMA, health, thermals and qualified capabilities |
| System | Existing network, sleep/WoL, profiles, tuples & gate, diagnostics, package/driver updates, services, logs, rollback/recovery and settings |

Exact navigation labels, grouping, layout and components are to be derived from the references; preserve deep links and previous API compatibility. An operator should recognize the same interaction patterns in the three products.

### Core operator journeys

**Install and run:** From the engine or model page choose a model, inspect source/license, choose compatible installed or installable backend, estimate download/conversion size, approve jobs, prepare artifact, select deployment intent, preview placement and effective memory, schedule or start, then verify readiness via health and a test inference. One GUI workflow, persisted operation states across browser close/reload. Signed package changes and licensing prompts are visible and reversible; no shell requirement.

**Configure and schedule:** Select model, preferred engine or Auto, quality/speed/context preference, weight and KV precision, context tokens per slot and total slots, device pool and priority. Reveal expert/tensor/layer placement, offload rules, speculative options, per-device budgets, endpoint and native config in Advanced. Show actual maximum model context and backend limitations. Set start policy, recurring/one-time window where supported, explicit timezone, startup/wake behavior, queue behavior, and activation/deactivation; confirm impact to other running deployments. Preview and validate with non-mutating backend call, show placement and conflict reasons, and offer alternatives; only commit on confirmation. Advanced options cannot be silently ignored.

**Operate multiple models:** Dashboard and resource view show reserved and observed capacity by physical device and deployment, context allocated vs populated, and spare usable space. Deploy a secondary model with controlled resource reservations, priority and contention. The GUI scheduler must allow viewing/editing/canceling pending starts, changing priorities, disabling schedules, draining a running instance, releasing resources and handling blocked jobs. Auto placement must explain when aggregate free VRAM is fragmented or an engine cannot place the desired tensors across devices. Do not kill running requests by default.

**Recover:** When package install, conversion, admission, model loading, engine startup, network or sleep/wake fails, show actionable reason, relevant redacted logs, retry/cancel/revert controls and the previous safe configuration. Persist operation state in the backend, reconcile after restart, and present recovery from the same pane. Retain safe rollback and existing headless access.

**Benchmark:** Select comparison model/config, matched settings, context occupancy, concurrency, prefill/decode, speculation, power and repeat count. Confirm resource conflicts before running; surface raw results, variance, qualification status, engine/driver/model revisions, aggregate and per-stream rates, time-to-first-token, p95/p99 latency, memory, energy and correctness from actual measurements.

## 5. Display and accessibility requirements

- Responsive browser layout on desktop/tablet/mobile, with keyboard-visible focus, logical tab order, named controls, semantic tables/headings/forms, adequate contrast in both themes (target WCAG 2.2 AA), screen-reader announcements for asynchronous progress and errors, and reduced-motion support. Do not encode state in color alone.
- Show requested vs effective configuration, normalized units (GiB, tokens, t/s, W, °C), per-slot vs aggregate context and actual vs estimated resource consumption. Annotate missing telemetry and stale samples; never imply an unsupported action is successful.
- Simple/advanced modes are progressive disclosure on the same form. Sensible defaults, explain changes before applying, preserve edits across navigation as appropriate, confirm destructive operations and provide safe undo/rollback where available.
- Use locale-aware formatting and canonical shared translation hooks; keep labels ready for existing ecosystem localization. Do not add independent visual or behavioral patterns to core components.
- Keep low-overhead incremental updates without full page reloads. Background work runs on the host and is not tied to browser sessions.

## 6. Frontend roadmap and acceptance gates

| Phase | Deliverable | Gate |
|---|---|---|
| M0 | Cross-product design/UX audit, reference screenshots, canonical tokens/patterns, migration plan | Reviewed against SmoothNAS and SmoothRouter; decisions captured in shared design specification |
| M1 | Consume the vetted SmoothGUI version, shared AppShell/routing/chrome and primitives | Existing surfaces continue working; shared package typecheck/build passes |
| M2 | Refactor existing pages and managed engine/deployment views | All existing management workflows preserved; all three engines start/stop/configure/monitor from web |
| M3 | Model library, async operations, conversion/cleanup | End-to-end discover/import -> prepare -> deploy without CLI, browser reload survives active jobs |
| M4 | Resource planning, scheduling, priorities, multi-model views | Preview validates actual per-device budgets, queue and schedule operations all accessible from GUI; conflict/recovery tests pass |
| M5/M6 | Heterogeneous topology, benchmark-driven recommendations, telemetry | Real capability and measured allocation/results distinguish targets from facts |
| M7 | Cross-product UX/visual hardening and accessibility, install/rollback recovery | Acceptance suite passes on actual built packages |

Run existing frontend TypeScript/Vite checks and extend with component tests, API-contract tests and mocked end-to-end workflows; use browser screenshot baselines at agreed viewport/theme matrix against the shared component release, common shell, pages and states. Test keyboard operation, contrast, screen-reader semantics and mobile navigation; test authenticated/read-only/mutation-denied state, restart recovery, stale telemetry, errors, cancel, queue and schedule conflicts. Existing system functionality (network, power/WoL, profiles, tuple inspection/gates, diagnostics, rollback and old Radiance configuration) has explicit regression scenarios. Physical appliance smoke tests complement mocked fixtures. Changes to shared primitives require cross-product visual review and independent release/upgrade validation, not screenshots alone.

The entire SmoothLLM GUI is in scope, not only new inference pages. UI quality and ecosystem parity are P0, with incremental migration preferred over a rewrite. The normal user must be able to manage, schedule, configure, observe and recover all accepted deployment types exclusively from the web GUI.
