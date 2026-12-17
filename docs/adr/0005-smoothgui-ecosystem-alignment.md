# ADR-0005: SmoothGUI Ecosystem Alignment and Frontend Architecture

- **Status:** Accepted (2026-12-17, M0)
- **Deciders:** SmoothLLM Platform Engineering
- **Related:** [GUI-DESIGN.md](../GUI-DESIGN.md), [M0-GUI-AUDIT.md](../M0-GUI-AUDIT.md), [ADR-0001](0001-management-daemon-state-and-auth.md), [ADR-0007](0007-aimee-and-aimee-native-integration.md)

## Context

The Smooth* ecosystem shares `@rakuensoftware/smoothgui` across SmoothNAS (`tierd-ui`), SmoothRouter (`routerd-ui`), SmoothLLM (`ui-smoothgui`), and Aimee (`aimee-runtime-web`). The M0 source and rendered screenshot audit ([M0-GUI-AUDIT.md](../M0-GUI-AUDIT.md)) established four concrete facts:

1. All three appliances vendor the identical `0.13.0` tarball (`sha256: fd967d8b...`), but `RakuenSoftware/smoothgui`'s `origin/main` is still on `0.12.3` (older warm terracotta palette), meaning `0.13.0` was built from uncommitted local blue-slate token edits.
2. SmoothNAS and SmoothRouter both use SmoothGUI's `<AppShell>`, `react-router-dom`, `AuthProvider`, `LoginPage`, `ToastProvider`, `I18nProvider`, `ThemeToggle`, `AlertsButton`, and `UserDropdown`, whereas SmoothLLM's 773-line `App.tsx` hand-rolls its own sidebar/header, duplicates 214 lines of `:root` tokens, uses local `useState` routing, puts a raw Bearer token input in the top bar, and runs a monolithic 11-way `Promise.all` refresh that overwrites unsaved form edits.
3. Rendered mobile screenshots (`390×844`) exposed a shared `AppShell.scss` bug: `.sidebar` stays `200 px` wide on phones without auto-collapsing into a drawer.
4. `debian/smoothllm-tools.install` still ships the zero-Node `ui/` fallback at `/usr/share/smoothllm/ui` instead of building and packaging `ui-smoothgui/dist`.

## Decision

### 1. Reconcile Upstream `RakuenSoftware/smoothgui` First (Pre-M1 Gate)

- Commit and tag the blue-slate token release (`v0.13.0` / `v0.14.0`) in `RakuenSoftware/smoothgui` (`--sg-primary: #2256a8` / `#78a9ff`, `--sg-sidebar-bg: #0c1420` / `#090e14`, `--sg-bg: #f3f6f9` / `#0d1219`, `--sg-radius-sm: 2px`) and mirror the canonical ecosystem UX specification there.
- Settle cross-product conventions upstream so SmoothNAS, SmoothRouter, SmoothLLM, and Aimee converge without product-specific restyling:
  - **Icons:** Monochrome geometric glyphs or inline monochrome SVG icons (SmoothNAS style), replacing mixed OS-dependent color emojis.
  - **Page headings:** Always use `<PageHeader>` (`sg-page-title`).
  - **Destructive confirmations:** Always use `<ConfirmDialog>`, never blocking `window.confirm()`.
  - **Provider stack:** `BrowserRouter -> I18nProvider -> ToastProvider -> AuthProvider -> AppShell` with optional `LanguagePicker`, `ThemeToggle`, `AlertsButton`, and `UserDropdown`.
- Contribute only generic cross-product primitives upstream to SmoothGUI (`0.14.0+`):
  1. Responsive mobile `AppShell` drawer/auto-collapse (`<= 768 px`, Escape/backdrop close, focus restoration).
  2. `OperationCenter` / `JobProgressDrawer` (built on `Drawer`, `Badge`, `pollJob`).
  3. `ResourceMeter` (accessible segmented allocation bar with legend, exact units, reserved vs. observed overlay, non-color-only text labels).
  4. `LogViewer` (monospace tail/filter/pause/copy panel with redaction banner).

### 2. Refactor `ui-smoothgui` onto Shared Shell, Per-View Queries, and Modular Pages

- Delete the 214 lines of duplicated `:root` CSS tokens in `ui-smoothgui/src/smoothgui.css` and consume `@rakuensoftware/smoothgui/styles` directly.
- Replace the hand-rolled sidebar, header, and raw Bearer token `<input>` with `<AppShell>`, `<LoginPage>`, `<AuthProvider>` (cookie session + CSRF per [ADR-0001](0001-management-daemon-state-and-auth.md)), `<ToastProvider>`, `<I18nProvider>`, and `react-router-dom` routes (`/dashboard`, `/models`, `/deployments`, `/scheduling`, `/engines`, `/aimee`, `/api-access`, `/hardware`, `/benchmarks`, `/system/{network,power,tuples,profiles,diagnostics}`). Keep `/radiance` redirecting cleanly to `/deployments`.
- Split `App.tsx` into feature modules under `ui-smoothgui/src/pages/*`, backed by a typed OpenAPI client (`ui-smoothgui/src/api/`) and per-view query hooks with overlap guards, stale-sample annotations, independent `<ErrorBoundary>` panels, and **strict dirty-form preservation** across background polls.
- Implement progressive disclosure across deployment/model forms: simple defaults upfront (including the single default-on **`Enable Aimee Native`** checkbox for supported models per [ADR-0007](0007-aimee-and-aimee-native-integration.md)) and an expandable **Advanced** section revealing native flags, per-device placement, and read-only effective config preview (`<DiffViewer>`).

### 3. Packaging and Fallback Boundary

- Package compiled `ui-smoothgui/dist` as `smoothllm-ui` (`/usr/share/smoothllm/ui`) built reproducibly in CI from pinned lockfiles ([ADR-0003](0003-native-engine-packaging-and-runtimes.md)).
- Preserve the zero-Node `ui/` bundle at `/usr/share/smoothllm/ui-fallback`, scoped strictly to emergency host recovery (health, network, rollback, power/WoL, TuneD reset, legacy service stop) and clearly labeled as recovery mode.

## Consequences

- SmoothLLM matches SmoothNAS and SmoothRouter visually and behaviorally across light/dark themes and desktop/mobile breakpoints.
- Operators gain deep-linkable URLs, browser login sessions, non-destructive background polling, persistent operation progress across reloads, and WCAG 2.2 AA accessible controls.
- Upstream SmoothGUI improvements (`AppShell` mobile drawer, `OperationCenter`, `ResourceMeter`, `LogViewer`) immediately benefit SmoothNAS, SmoothRouter, and Aimee without forcing backend changes on those products.

## Verification

- CI enforces `npm ci && npm run typecheck && npm run build`, unit/component tests (dirty-form preservation, read-only/mutation-guard states, default-on `Aimee Native` checkbox behavior, keyboard focus), and Playwright visual regression baselines across light/dark and desktop (`1440×900`) / mobile (`390×844`) viewports using synthetic fixtures.
