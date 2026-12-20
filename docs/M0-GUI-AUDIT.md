# Milestone 0 (M0) Cross-Product SmoothGUI Audit and Migration Plan

Status: completed M0 design and UX audit (2026-12-17). Audits source code and rendered interfaces of SmoothNAS, SmoothRouter, and SmoothLLM against `@rakuensoftware/smoothgui`, establishes the canonical ecosystem patterns to mirror into `RakuenSoftware/smoothgui`, and defines the per-page SmoothLLM migration matrix (including first-class Aimee management and the default-on `Enable Aimee Native` model-install workflow). See [GUI design](GUI-DESIGN.md), [ADR-0005](adr/0005-smoothgui-ecosystem-alignment.md), and [ADR-0007](adr/0007-aimee-and-aimee-native-integration.md).

## 1. Shared Package Inventory and Version Drift

### 1.1 Vendored Tarball Verification

All three appliances vendor the byte-identical `@rakuensoftware/smoothgui` `0.13.0` tarball (and Aimee's `aimee-runtime-web` likewise adopts `@rakuensoftware/smoothgui`):

| Product | Vendored Artifact | SHA-256 |
|---|---|---|
| SmoothLLM | `ui-smoothgui/vendor/rakuensoftware-smoothgui-0.13.0.tgz` | `fd967d8b9ff5957dfa7004ec2a10701d890cb3970534bfd79a325cb32ce4c3b5` |
| SmoothNAS | `tierd-ui/vendor/rakuensoftware-smoothgui-0.13.0.tgz` | `fd967d8b9ff5957dfa7004ec2a10701d890cb3970534bfd79a325cb32ce4c3b5` |
| SmoothRouter | `routerd-ui/vendor/rakuensoftware-smoothgui-0.13.0.tgz` | `fd967d8b9ff5957dfa7004ec2a10701d890cb3970534bfd79a325cb32ce4c3b5` |

### 1.2 Critical Upstream Repository Drift (`RakuenSoftware/smoothgui`)

Inspection of `/home/virant/dev/smoothgui` revealed source-vs-tarball drift that must be resolved before M1 upstream component work:

- `origin/main` is at commit `57d8308` (`package.json` `0.12.3`) carrying the older warm terracotta palette (`--sg-primary: #b54c2b`, `--sg-sidebar-bg: #22231f`, `--sg-bg: #f1efe8`).
- The vendored `0.13.0` tarball was built from **uncommitted local working-tree modifications** (`package.json`, `package-lock.json`, `src/lib/styles/_tokens.scss`, `src/lib/styles/base.scss`) introducing the cool blue-slate palette (`--sg-primary: #2256a8` / `#78a9ff` dark, `--sg-sidebar-bg: #0c1420` / `#090e14` dark, `--sg-bg: #f3f6f9` / `#0d1219` dark).
- **Action before M1:** Commit, review, and tag `v0.13.0` (or `v0.13.1` with mobile `AppShell` fix) in `RakuenSoftware/smoothgui` so all products consume a clean, tagged release with matching source and lockfiles.

### 1.3 Existing Exported Primitives (`@rakuensoftware/smoothgui` `0.13.0`)

`smoothgui/src/index.ts` already exports **44+ components, contexts, and utilities**:

- **Shell & auth:** `AppShell`, `LoginPage`, `ForcedPasswordChange`, `AuthProvider` (`useAuth`), `ThemeToggle`, `AlertsButton`, `UserDropdown`, `I18nProvider` (`useI18n`, `englishTranslations`, `dutchTranslations`), `ToastProvider` (`useToast`), `Toast`.
- **Console UI:** `PageHeader`, `Panel`, `DataTable`, `Field`, `Button`, `Switch`, `ChipSelect`, `Picker`, `Tabs`, `Drawer`, `Modal`, `ConfirmDialog`, `Disclosure`, `Badge`, `StatusDot`, `InlineStatus`, `EmptyState`, `ErrorBoundary`, `KeyValue`, `DiffViewer`, `Wizard`, `SettingsMenu`, `Spinner`, `AutoGrowTextarea`, `CoachMark`, `DataFigure`.
- **Utilities & theme:** `apiFetch`, `apiFetchForm`, `ApiError`, `extractError`, `pollJob`, `tokens`, `themePreloadScript`, `activeTheme`, `applyTheme`.

---

## 2. Three-Product Source and UX Comparison

| Dimension | SmoothNAS (`tierd-ui`, SmoothGUI `0.13.0`) | SmoothRouter (`routerd-ui`, SmoothGUI `0.13.0`) | SmoothLLM (`ui-smoothgui` + `ui/` fallback) |
|---|---|---|---|
| **Shell & chrome** | Shared `<AppShell>` (`appName="SmoothNAS"`, `appNameShort="SN"`) | Shared `<AppShell>` (`appName="SmoothRouter"`, `appNameShort="SR"`) | Custom `<aside>` + `<header>` hand-rolled in 773-line `App.tsx`; duplicates 214 lines of `:root` tokens in `smoothgui.css` |
| **Routing** | `react-router-dom` (`BrowserRouter`, 20+ routes, `<Outlet />`, protected layout) | `react-router-dom` (`BrowserRouter`, 7 routes, `<RequireAuth>`) | Local `useState<NavRoute>` (despite `react-router-dom` in `package.json`); breaks deep links & browser history |
| **Nav sections & icons** | 6 sections (`Overview`, `Hardware`, `Storage`, `Sharing`, `Containers`, `System`); mostly monochrome geometric glyphs with 3 color emojis (warning, globe, person) | 2 sections (`Main`, `Configuration`); all color emojis (chart, globe, shield, home, link, lock, gear) | 4 sections (`Overview`, `Inference`, `Hardware`, `System`); mixed geometric glyphs and color emojis |
| **Top bar** | `<LanguagePicker />`, `<ThemeToggle />`, `<AlertsButton />`, `<UserDropdown />` (account, reboot/shutdown confirm dialogs, logout) | `<ThemeToggle />`, `<AlertsButton />`, `<UserDropdown />` (sign out) | Product title + mutations badge + **raw `<input type="password">` Bearer token box** + `<ThemeToggle />` + Refresh button |
| **Auth flow** | `AuthProvider` (`sn_*`) + `LoginPage` + server session cookie + 30 min idle timeout | `AuthProvider` (`smoothrouter_*`) + `LoginPage` + forced password change | No login page; raw Bearer token stored in `sessionStorage` |
| **i18n** | Full `I18nProvider` + `t()` catalogs + server/browser locale sync + `LanguagePicker` | Wraps `I18nProvider` (defaults to English) | None; hardcoded English strings |
| **Feedback & dialogs** | `ToastProvider`, `<ConfirmDialog>` for reboot/shutdown, inline `.success`/`.error-msg`, `window.confirm()` on updates | `ToastProvider`, inline `.alert.error`/`.warning`, `window.confirm()` on destructive actions | Single page-level `error`/`notice` banners; no toasts, no `<ConfirmDialog>` |
| **Data fetching** | `PreloadProvider` with keyed invalidation + page-level `5 s` hardware polling | Page-level `useEffect` + `5 s` utilization polling with overlap guard (`refreshing` flag) | Monolithic 11-way `Promise.all` refresh that **overwrites in-progress form edits** on every refresh |
| **Charts / meters** | Custom SVG `Sparkline` (`Dashboard.tsx`) + `BenchChart.tsx` | Native `<progress>` capacity cards + custom SVG DNS chart (`app.css`) | None; raw JSON `<pre>` on Diagnostics and plain tables on Power |
| **Long-running jobs** | Polling stages (`Updates.tsx`, `pollJob` / `/api/jobs/{id}`) | Polling state machine (`System.tsx`: `checking/downloading/verifying/installing/restarting`) | None; synchronous `POST` calls only |
| **Packaged artifact** | Compiled Vite bundle (`dist/smoothnas-ui`) | Compiled Vite bundle (`dist/smoothrouter-ui`) | `debian/smoothllm-tools.install` ships legacy zero-Node `ui/` instead of `ui-smoothgui/dist` |

---

## 3. Rendered Reference Screenshots and Visual Findings

All 17 reference screenshots were captured on 2026-12-17 using Chromium `156.0.8078.79` (`--headless=new`) against local fixture servers serving **100% synthetic fixture data** (RFC 5737 TEST-NET addresses `192.0.2.x` / `198.51.100.x`, locally administered MACs `02:00:00:00:xx:xx`, zero real host data).

- **Captured bundle versions:**
  - SmoothNAS: `tierd-ui/dist/smoothnas-ui` (built with `@rakuensoftware/smoothgui@0.13.0`, SHA-256 `fd967d8b...`)
  - SmoothRouter: `routerd-ui/dist/smoothrouter-ui` (built with `@rakuensoftware/smoothgui@0.13.0`, SHA-256 `fd967d8b...`)
  - SmoothLLM: `ui/` zero-Node fallback currently packaged by `debian/smoothllm-tools.install` *(Note: `node` is not installed on the M0 audit workstation, so `ui-smoothgui/dist` was audited from source and its vendored `0.13.0` tarball; `ui-smoothgui` rendered baselines will be added in M1 CI alongside `npm ci && npm run build`).*

| Category | Product | Theme | Viewport | Reference File |
|---|---|---|---|---|
| Login | SmoothNAS | Light | `1440×900` | [smoothnas-login-light-desktop.png](assets/m0-gui-reference/smoothnas-login-light-desktop.png) |
| Login | SmoothNAS | Dark | `1440×900` | [smoothnas-login-dark-desktop.png](assets/m0-gui-reference/smoothnas-login-dark-desktop.png) |
| Login | SmoothRouter | Light | `1440×900` | [smoothrouter-login-light-desktop.png](assets/m0-gui-reference/smoothrouter-login-light-desktop.png) |
| Dashboard | SmoothNAS | Light | `1440×900` | [smoothnas-dashboard-light-desktop.png](assets/m0-gui-reference/smoothnas-dashboard-light-desktop.png) |
| Dashboard | SmoothNAS | Dark | `1440×900` | [smoothnas-dashboard-dark-desktop.png](assets/m0-gui-reference/smoothnas-dashboard-dark-desktop.png) |
| Dashboard (mobile) | SmoothNAS | Light | `390×844` | [smoothnas-dashboard-light-mobile.png](assets/m0-gui-reference/smoothnas-dashboard-light-mobile.png) |
| Dashboard | SmoothRouter | Light | `1440×900` | [smoothrouter-dashboard-light-desktop.png](assets/m0-gui-reference/smoothrouter-dashboard-light-desktop.png) |
| Dashboard | SmoothRouter | Dark | `1440×900` | [smoothrouter-dashboard-dark-desktop.png](assets/m0-gui-reference/smoothrouter-dashboard-dark-desktop.png) |
| Dashboard (mobile) | SmoothRouter | Dark | `390×844` | [smoothrouter-dashboard-dark-mobile.png](assets/m0-gui-reference/smoothrouter-dashboard-dark-mobile.png) |
| List / Edit (Network) | SmoothNAS | Light | `1440×900` | [smoothnas-network-light-desktop.png](assets/m0-gui-reference/smoothnas-network-light-desktop.png) |
| List / Edit (Network) | SmoothRouter | Light | `1440×900` | [smoothrouter-network-light-desktop.png](assets/m0-gui-reference/smoothrouter-network-light-desktop.png) |
| List / Edit (Network) | SmoothRouter | Dark | `1440×900` | [smoothrouter-network-dark-desktop.png](assets/m0-gui-reference/smoothrouter-network-dark-desktop.png) |
| Settings & Long-Running Task | SmoothNAS | Light | `1440×900` | [smoothnas-updates-light-desktop.png](assets/m0-gui-reference/smoothnas-updates-light-desktop.png) |
| Settings & Long-Running Task | SmoothRouter | Light | `1440×900` | [smoothrouter-system-light-desktop.png](assets/m0-gui-reference/smoothrouter-system-light-desktop.png) |
| Fallback UI (current `.deb`) | SmoothLLM `ui/` | Light | `1440×900` | [smoothllm-fallback-light-desktop.png](assets/m0-gui-reference/smoothllm-fallback-light-desktop.png) |
| Fallback UI (current `.deb`) | SmoothLLM `ui/` | Dark | `1440×900` | [smoothllm-fallback-dark-desktop.png](assets/m0-gui-reference/smoothllm-fallback-dark-desktop.png) |
| Fallback UI (mobile) | SmoothLLM `ui/` | Light | `390×844` | [smoothllm-fallback-light-mobile.png](assets/m0-gui-reference/smoothllm-fallback-light-mobile.png) |

### Key Rendered Findings

1. **Consistent desktop visual identity between SmoothNAS and SmoothRouter:** Both share the exact `232 px` dark sidebar (`#0c1420` light / `#090e14` dark), `56 px` top bar, `#f3f6f9` / `#0d1219` canvas, sharp hairline borders (`--sg-radius-sm: 2px`), tabular typography, and dark-band `LoginPage`.
2. **Real mobile defect in shared `AppShell.scss`:** At `390×844`, `AppShell.scss` sets `@media (max-width: 720px) { .sidebar { width: 200px; } }` without auto-collapsing or switching to an overlay drawer, leaving only `190 px` for main page content on phones until the operator manually collapses the sidebar. Fix upstream in `SmoothGUI` (`0.14.0`).
3. **Zero-Node fallback UI ignores dark theme:** `smoothllm-fallback-light-desktop.png` and `smoothllm-fallback-dark-desktop.png` render byte-identically (`92,293` bytes) because `ui/style.css` lacks `[data-theme="dark"]` support. That is acceptable for a minimal recovery UI once compiled `ui-smoothgui/dist` becomes the primary `/usr/share/smoothllm/ui` bundle, provided the fallback stays clearly labeled as recovery mode.
4. **Divergences settled between SmoothNAS and SmoothRouter:**
   - **Navigation icons:** Standardize on **monochrome geometric glyphs or inline monochrome SVG icons** (SmoothNAS direction), avoiding mixed OS-dependent color emojis (SmoothRouter).
   - **Page headings:** Standardize on SmoothGUI's `<PageHeader>` component (`sg-page-title`) instead of hand-coded `<h1>` (SmoothRouter) or `.page-header` divs (SmoothNAS).
   - **Destructive confirmations:** Standardize on SmoothGUI's `<ConfirmDialog>` (SmoothNAS top bar) rather than blocking `window.confirm()` calls (SmoothRouter & SmoothNAS updates).
   - **Provider composition:** Standardize on SmoothRouter's clean `BrowserRouter -> I18nProvider -> ToastProvider -> AuthProvider -> AppShell` composition plus SmoothNAS's `LanguagePicker` / localized nav catalog pattern.

---

## 4. Upstream SmoothGUI Additions Required

Keep SmoothLLM domain logic in `smoothllm`, and contribute only generic, cross-product primitives upstream to `RakuenSoftware/smoothgui` (after reconciling `0.13.0`):

1. **`AppShell` responsive mobile drawer/auto-collapse** (`<= 768 px` defaults to collapsed or slide-over drawer with Escape/backdrop close and focus restoration).
2. **`OperationCenter` / `JobProgressDrawer`:** Reusable async job tray and progress list built on top of `Drawer`, `Badge`, and `pollJob` (reusable by SmoothNAS updates/tiering/backups, SmoothRouter updates, and SmoothLLM downloads/conversions/benchmarks).
3. **`ResourceMeter`:** Accessible segmented horizontal capacity/allocation bar with legend, exact units (`GiB`, `%`), reserved vs. observed overlay, and non-color-only text labels (reusable for SmoothNAS tier capacity, SmoothRouter memory/disk, and SmoothLLM per-GPU VRAM/KV/weights).
4. **`LogViewer`:** Monospace tail/filter/copy panel with pause/follow, severity filtering, and redaction notice (reusable for SmoothNAS container/service logs, SmoothRouter system logs, and SmoothLLM engine/job logs).

---

## 5. SmoothLLM Information Architecture and Per-Page Migration Matrix

### 5.1 Proposed Single-Pane Navigation (Reconciled with SmoothNAS / SmoothRouter)

| Section | Route | Label | Icon | Phase |
|---|---|---|---|---|
| **Overview** | `/dashboard` | Dashboard | `square` | M1/M2 |
| **Inference** | `/models` | Models | `list` | M3 |
| **Inference** | `/deployments` | Deployments | `diamond` | M2 |
| **Inference** | `/scheduling` | Scheduling & Resources | `arrows` | M4 |
| **Inference** | `/engines` | Engines | `grid` | M2 |
| **Inference** | `/aimee` | Aimee & Native | `node` | M2 |
| **Inference** | `/api-access` | API Access | `key` | M2 |
| **Hardware** | `/hardware` | Hardware & Topology | `target` | M2/M5 |
| **Hardware** | `/benchmarks` | Benchmarks | `timer` (monochrome SVG) | M6 |
| **System** | `/system/network` | Network | `hex` | M2 |
| **System** | `/system/power` | Power & WoL | `bolt` (monochrome SVG) | M2 |
| **System** | `/system/tuples` | Tuples & Gate | `star` | M2 |
| **System** | `/system/profiles` | TuneD Profiles | `sliders` (monochrome SVG) | M2 |
| **System** | `/system/diagnostics` | Diagnostics & Recovery | `pulse` | M2 |

Legacy route `/radiance` redirects cleanly to `/deployments` (or `/engines/radiance` with existing Radiance adoption banner) so existing bookmarks remain valid.

### 5.2 Migration Matrix for Existing SmoothLLM Pages

| Existing Page (`App.tsx`) | Preserved Workflows & API Bindings | Target SmoothGUI Replacements | Visual Reference | Regression Tests & Fallback Notes |
|---|---|---|---|---|
| **Dashboard** (`route="dashboard"`) | Service health, active TuneD profile, Radiance status, sleep/WoL summary, network up count (`GET /health`, `/profiles`, `/radiance`, `/power`, `/network`) | `<PageHeader>`, `.cards` KPI grid, `<Panel>`, `<ResourceMeter>` (M4+), `<Badge>`, `<StatusDot>`, per-view query hook | [SmoothNAS Dashboard](assets/m0-gui-reference/smoothnas-dashboard-light-desktop.png), [SmoothRouter Dashboard](assets/m0-gui-reference/smoothrouter-dashboard-light-desktop.png) | Verify degraded/read-only/auth-expired states, `5 s` non-overlapping polling, stale-sample indicator; fallback `ui/` retains read-only summary |
| **Radiance** (`route="radiance"`) | Inspect binary/config/service, edit `kv-cache-dtype`, `max-num-seqs`, `max-model-len`, `tp`, raw YAML, `start/stop/restart` (`GET /radiance`, `POST /radiance/configure`, `/radiance/service`) | Absorbed into `/deployments` (Radiance adapter + adoption banner for legacy `/etc/smoothllm/radiance.yaml` & `aimee-native-radiance.service`); `<PageHeader>`, `<Panel>`, `<Field>`, `<Switch>`, `<Disclosure>` for raw YAML, `<ConfirmDialog>` for stop/restart, `<DiffViewer>` for dry-run preview | [SmoothNAS Updates](assets/m0-gui-reference/smoothnas-updates-light-desktop.png) | Multi-model YAML non-destruction test, dry-run validation preview, read-only disabled controls, rollback snapshot verification |
| **Network** (`route="network"`) | Interface table (operstate, mode, IPv4, MAC) + static/DHCP `systemd-networkd` editor (`GET /network`, `POST /network/configure`) | `<PageHeader>`, `<DataTable>`, `<Panel>`, `<Field>`, `<Badge>`, `<ConfirmDialog>` with safe-apply warning before changing active interface | [SmoothNAS Network](assets/m0-gui-reference/smoothnas-network-light-desktop.png), [SmoothRouter Network](assets/m0-gui-reference/smoothrouter-network-light-desktop.png) | Dirty-form preservation across background refresh, CIDR validation, DHCP vs. static toggle, mutation-guard disabled state; retained in `ui/` fallback |
| **Power & WoL** (`route="power"`) | Arm WoL, AMD GPU DPM policy (`compute_auto` / `layer_split_high` / `restore`), per-GPU PCI BDF telemetry table, `smoothllm-sleepd` toggle & policy form (`GET /power`, `POST /power/{enable-wol,dpm,sleep-daemon,config}`) | `<PageHeader>`, `<Panel>`, `<DataTable>` for per-card DPM & sensors, `<Field>`, `<Switch>`, `<Button>`, `<ConfirmDialog>` for opt-in `layer_split_high` | [SmoothRouter System](assets/m0-gui-reference/smoothrouter-system-light-desktop.png) | Minutes-to-seconds round-trip conversion, dirty-form preservation, sleep-inhibition visibility (M4), ordered stop of `smoothllm-aimee-native@*` before engines, DPM restore verification; retained in `ui/` fallback |
| **Tuples & Gate** (`route="tuples"`) | List tuples, run `/verify` and `/gate`, inspect pass/warn/fail checks (`GET /tuples`, `/tuples/recommend`, `/tuples/{id}/verify`, `/tuples/{id}/gate`) | `<PageHeader>`, `<DataTable>`, `<Panel>`, `<Badge>` per check status, `<KeyValue>`, `<Disclosure>` for raw JSON | [SmoothRouter Dashboard](assets/m0-gui-reference/smoothrouter-dashboard-light-desktop.png) | Pass/warn/fail check rendering without color-only cues, recommended tuple highlight, keyboard-navigable actions |
| **TuneD Profiles** (`route="profiles"`) | List packaged profiles, highlight active, activate with mutation guard (`GET /profiles`, `POST /profiles/select`) | `<PageHeader>`, `<DataTable>`, `<Badge>`, `<Button>`, `<ConfirmDialog>` before switching profile | [SmoothNAS Network](assets/m0-gui-reference/smoothnas-network-light-desktop.png) | Active profile disabled button, dry-run preview, toast confirmation on switch; retained in `ui/` fallback |
| **Diagnostics** (`route="diagnostics"`) | Inspect raw diagnostics, topology, APT policy, rollback status/plan (`GET /diagnostics`, `/topology`, `/apt`, `/rollback`, `/rollback/plan`) | Split hardware topology into `/hardware` (`<Panel>`, `<DataTable>`, `<KeyValue>`); keep APT/rollback/logs/raw JSON export in `/system/diagnostics` with `<Tabs>`, `<Disclosure>`, `<LogViewer>` | [SmoothRouter System](assets/m0-gui-reference/smoothrouter-system-light-desktop.png) | Redacted export verification, LKG rollback plan visibility, partial API failure isolation via `<ErrorBoundary>` |

### 5.3 First-Class Aimee (`/aimee`) and Default-On `Enable Aimee Native` Model Install UX

Per [ADR-0007](adr/0007-aimee-and-aimee-native-integration.md), Aimee and `aimee-native` integrate into the single-pane SmoothGUI workflow with zero CLI requirements:

- **Single default-on checkbox on `/models` install and `/deployments` create/edit:**
  - Whenever an operator installs or deploys any of the 6 canonical `SUPPORTED_MODELS` (`gemma4-e2b`, `gemma4-e4b`, `gemma4-12b`, `gemma4-26b`, `qwen3-8-27b`, `qwen4-35b-a3b`), the form displays:
    - **`[x] Enable Aimee Native (native memory & CLI tool banks)`** (checked ON by default).
  - Unchecking opts cleanly out to direct/gateway inference with zero sidecar overhead.
  - On unsupported models, the checkbox renders unchecked and disabled with an inline plain-language explanation naming the currently supported model set.
  - All fine-grained tuning knobs (`--store all|user|kb`, `--limit-tokens 64..8192`, `--native-tools` default ON, `--native-budget-tokens 16384`, `--no-warm-on-cold`) and the effective engine config diff (`prefix-cache-mib`, `checkpoint-policy`, `--slot-save-path`, Strata prefix cache) live inside `<Disclosure>` (**Advanced**) so the default install flow remains a single pre-checked checkbox.
- **`/aimee` management page:**
  - Displays local Aimee Server health (`:8743` mTLS / `:8443` web link), thin CLI and `smoothllm-aimee-native` package versions, mTLS enrollment status (local appliance auto-enrollment or remote Aimee host single-use invitation enrollment without storing secrets in SQLite), active `smoothllm-aimee-native@*` bridges, fail-closed `503` warnings if Aimee authority is unreachable, and `<DataTable>` of supported models and qualification tiers.

### 5.4 Zero-Node Fallback UI (`ui/`) Scope

- Move `ui/{index.html,app.js,style.css}` from `/usr/share/smoothllm/ui` to `/usr/share/smoothllm/ui-fallback` (reachable via explicit recovery flag `--ui-dir /usr/share/smoothllm/ui-fallback` or `/fallback/` if needed) once `ui-smoothgui/dist` ships in M1.
- Scope `ui/` strictly to emergency host operations (health, network recovery, rollback inspection, power/WoL, TuneD profile reset, and legacy service stop) rather than duplicating managed inference workflows.
