# Milestone 0 (M0) Source, Engine, Packaging, and Runtime Audit

Status: completed investigation (2026-12-17). Establishes the verified source baseline, upstream engine capability pins, packaging boundaries, first-class Aimee / `aimee-native` integration architecture, and heterogeneous AMD blockers before M1 implementation begins. See [Managed inference](INFERENCE-PLATFORM.md), [GUI design](GUI-DESIGN.md), [Heterogeneous AMD](HETEROGENEOUS-AMD.md), [M0 GUI audit](M0-GUI-AUDIT.md), and [ADRs](adr/README.md).

## 1. SmoothLLM Backend, API, Service, and Packaging Audit

### 1.1 Administration Service and Python Codebase

- **Runtime footprint:** `pyproject.toml` declares `requires-python = ">=3.11"` with `dependencies = []` (100% Python stdlib; `sqlite3` is available without adding third-party packages). Five console entrypoints ship today: `smoothllm-diag`, `smoothllm-bench`, `smoothllm-admin`, `smoothllm-power`, and `smoothllm-wake`.
- **Test baseline:** `PYTHONPATH=src python3 -m unittest discover -s tests` passes **102/102** tests (`7.85 s`).
- **HTTP service (`src/smoothllm/admin_api.py`):** Stdlib `ThreadingHTTPServer` bound to `127.0.0.1:8420`, exposing **25 routes** documented in `docs/ADMIN-API.openapi.json` (`17 GET`, `8 POST`):
  - `GET`: `/api/v1/health`, `/diagnostics`, `/manifest`, `/topology`, `/apt`, `/network`, `/radiance`, `/power`, `/rollback`, `/rollback/plan`, `/profiles`, `/tuples`, `/tuples/recommend`, `/tuples/{tuple_id}/verify`, `/tuples/{tuple_id}/gate`, `/benchmarks`, `/benchmarks/{filename}`.
  - `POST`: `/api/v1/profiles/select`, `/power/enable-wol`, `/power/config`, `/power/sleep-daemon`, `/power/dpm`, `/network/configure`, `/radiance/configure`, `/radiance/service`.
- **Current auth & mutation model:**
  - `GET /api/v1/health` is unauthenticated; all other endpoints check an optional static `--auth-token` Bearer header (`_check_auth()`).
  - All `POST` endpoints fail closed with `403` unless `--allow-mutations` is enabled.
  - **Gap:** No cookie/session login, CSRF protection, password/token rotation, or role/audit trail exists for SmoothGUI's `AuthProvider`/`LoginPage` flow. See [ADR-0001](adr/0001-management-daemon-state-and-auth.md).

### 1.2 Radiance Configuration Helper (`src/smoothllm/radiance.py`)

- **Hardcoded single-service scope:** Defaults to `/etc/smoothllm/radiance.yaml`, `/opt/radiance/bin/radiance`, and `radiance.service`.
- **Single-model YAML parser limitation:** `parse_radiance_yaml()` (`src/smoothllm/radiance.py:87-131`) and `update_radiance_yaml()` (`:134-212`) explicitly stop at the first sibling entry under `models:` (line 124: *"Reached a sibling model entry; keep parsing the first model only"*), and `configure_radiance()` models only four fields (`kv-cache-dtype`, `max-num-seqs`, `max-model-len`, `tp`) plus raw YAML overwrite.
- **Migration risk:** Existing hosts (including `.252`) run custom drop-ins, persistent `/run/radiance-ngram` tmpfs launchers (`docs/POWER-MANAGEMENT.md`), and `aimee-native-radiance.service`. M2 must support non-destructive adoption/import, snapshots, dry-run validation, and backward-compatible `/api/v1/radiance*` behavior without overwriting sibling models or externally managed units. See [ADR-0002](adr/0002-engine-adapter-capability-contract.md).

### 1.3 Systemd, Nginx, and Operational Hardening

- **`packaging/systemd/smoothllm-admin.service`:**
  - Provisions `StateDirectory=smoothllm` (`/var/lib/smoothllm`, mode `0750`), which provides the right durable home for the SQLite state store and managed artifact metadata.
  - **Hardening gaps:** Runs as `root` with `ProtectSystem=strict`, `ReadOnlyPaths=/`, and `ReadWritePaths=/etc/smoothllm /etc/systemd/network`. No privilege separation exists yet between HTTP/model-conversion code and privileged host actions (`systemctl`, `tuned-adm`, `ethtool`, sysfs DPM writes). In addition, `POST /api/v1/power/dpm` writes `/run/smoothllm-amd-dpm-state.json` (`src/smoothllm/admin_api.py:461`), which sits outside `ReadWritePaths` unless `RuntimeDirectory=smoothllm` is used or `/run` is explicitly permitted.
  - Intentionally avoids `RestrictFileSystems=` because SmoothKernel currently disables BTF/BPF LSM (`docs/BUILD-PACKAGING-RESEARCH.md`).
- **`packaging/nginx/smoothllm-admin.conf`:**
  - Listens on `443 ssl` (HTTP/2) and redirects `80 -> 443`, serving `/usr/share/smoothllm/ui` with SPA `try_files` and proxying `/api/v1/` to `127.0.0.1:8420`.
  - **Streaming gap:** `proxy_read_timeout 30s;` and default proxy buffering will prematurely terminate SSE/log streams and long-running validation responses unless streaming endpoints use dedicated `proxy_buffering off` and extended read timeouts.
- **`packaging/systemd/smoothllm-sleepd.service` & `smoothllm-wake-proxy.service`:**
  - `smoothllm-sleepd` polls `/etc/smoothllm/power.json` (`watched_tcp_ports`, `stop_services_before_sleep`, which already anticipates `aimee-native-radiance.service` alongside `radiance.service`). Managed deployments, bound `smoothllm-aimee-native@*` bridges, active download/conversion jobs, and imminent scheduled starts must integrate cleanly with sleep inhibition and selective post-wake restoration ([ADR-0004](adr/0004-scheduling-resource-planning-and-power.md)).

### 1.4 Debian Packaging, Release Pipeline, and SmoothAPT

- **Existing binary packages (`debian/control`, `packaging/build.sh`):**
  - `debian/control` builds three `Architecture: all` packages: `smoothllm-tools`, `smoothllm-tuned-profiles`, and `smoothllm-apt-config`.
  - `packaging/build.sh` builds three signed-key channel packages: `smoothllm-rocm-repo`, `smoothllm-cuda-repo`, and `smoothllm-mesa-backports`, verifying GPG key fingerprints (`AMD_FPR`, `NVIDIA_FPR`) at build time.
  - `.github/workflows/release.yml` builds all `.deb` packages and the `smoothiso` hybrid BIOS+UEFI ISO, generates `SHA256SUMS` and Sigstore attestations (`actions/attest-build-provenance@v2`), and publishes GitHub Releases.
  - `smoothapt/conf/sources` already ingests `RakuenSoftware/smoothllm` into `public` / `smoothllm` with `attestation` verification.
- **UI packaging gap:** `debian/smoothllm-tools.install` currently copies `ui/{index.html,app.js,style.css}` (the zero-Node static fallback) into `/usr/share/smoothllm/ui` and never builds or installs `ui-smoothgui/dist`. In M1, compiled SmoothGUI must be built reproducibly and shipped (`smoothllm-ui`), with the zero-Node recovery UI preserved under `/usr/share/smoothllm/ui-fallback`.
- **Architecture & license boundary:** Managed engine packages (`llama.cpp`, `Radiance`, `Strata`) and first-class Aimee packages (`smoothllm-aimee-cli`, `smoothllm-aimee-server`, `smoothllm-aimee-native`) require `Architecture: amd64` native builds (and later `arm64` where qualified), separate from the `Architecture: all` control/config packages, with `AGPL-3.0-only` components cleanly isolated in their own `.deb` packages. See [ADR-0003](adr/0003-native-engine-packaging-and-runtimes.md) and [ADR-0007](adr/0007-aimee-and-aimee-native-integration.md).

---

## 2. Upstream Engine Audit (Pinned Snapshots as of 2026-12-17)

| Engine | Upstream Repository | Verified Tag / Commit | Date (UTC) | License | Primary Packaging Shape |
|---|---|---|---|---|---|
| **llama.cpp** | `github.com/ggml-org/llama.cpp` | `v1.2.0` (`7b923e60af99`) | 2026-12-16 | **MIT** | Single `llama-server` / `llama-bench` binary + `GGML_BACKEND_DL=ON` dynamic backend `.so` plugins |
| **Radiance** | `codeberg.org/StillDeadcode/radiance` | `2.10.1` (`fb0b4a3cfdf4`) | 2026-12-16 | **Apache-2.0** | C++20/HIP core binary + C-ABI `arch/*.so` (63) and per-target kernel `.so` plugins (`libr4d`, `libr3d`, `libr2d`, `libhalo`, `libv20`, `libcdna`, `libgeneric`, `libavx`, `libref`, `libquant`) |
| **Strata** | `github.com/Niko1221/Strata` | `v0.2.33` (`4f07a6b1821d`) / engine `0.1.83` | 2026-12-16 | **MIT** | Multi-binary geometry × backend matrix (`strata-engine`, `strata-q4-lite`, `strata-hy4`, `strata-inkling`, `strata-ling32`, plus `strata-control`) |

### 2.1 llama.cpp Findings

- **Build & dispatch:** `-DGGML_BACKEND_DL=ON -DGGML_CPU_ALL_VARIANTS=ON -DGGML_NATIVE=OFF` is already benchmarked in `docs/BENCHMARK-RESULTS-0.1.md` and `docs/USERSPACE-ABI-RESEARCH.md` (`+144.5%` AMD `pp64`, `+442.2%` Intel `pp512`).
- **Backends:** Dynamic loading cleanly splits CPU ISA variants (`libggml-cpu-*.so`), Vulkan (`libggml-vulkan.so`), HIP (`libggml-hip.so`), CUDA (`libggml-cuda.so`), and SYCL (`libggml-sycl.so`) into optional runtime-matched subpackages without forcing NVIDIA or ROCm dependencies onto CPU/Vulkan-only hosts.
- **Model support:** Broad GGUF coverage across dense and MoE architectures, standard OpenAI-compatible HTTP server, slot telemetry, `--slot-save-path` snapshots (used directly by `aimee-native serve-llamacpp`), and speculative decoding.

### 2.2 Radiance Findings

- **Modular architecture (`fb0b4a3cfdf4`):**
  - **63 model architecture plugins** under `arch/` (including `qwen35_bf16`, `qwen35_fp8`, `qwen4exp_fp8`, `gemma4`, `gemma4_bf16`, `glm5next`, `deepseek41`, `hyv4flash`, `bailing_hybrid`, `qwen3_embed`, `modernbert`, `nomicbert`).
  - **10 kernel libraries:** `libr4d` (RDNA4), `libr3d` (RDNA3 `gfx1100`), `libr2d` (RDNA2), `libhalo` (`gfx1151`), `libv20` (Vega 20 / MI50 `gfx906`), `libcdna`, `libgeneric`, `libavx`, `libref`, `libquant`.
  - **Native placement, fleet & native-bank support:** `core/place/` already implements heat-driven expert placement (`heat.cpp`, `mover.cpp`, `planner.cpp`, `stager.cpp`, `expert_memory.h`, `residency_iface.h`, `xstats.cpp`), and Radiance supports native multi-model fleets (`models:`, `cards:`, `park:`, `flex:`) plus `/v1/native/banks` and `/v1/native/tools` used by `aimee-native serve-radiance`.
- **Artifact format:** Requires native RAD artifacts (and architecture-matched kernel code objects); conversion/preparation must be managed as an async job with disk/RAM preflight and cache key tracking.

### 2.3 Strata Findings (Critical Packaging & Adapter Constraints)

Inspection of `Niko1221/Strata` `v0.2.33` (`engine/CMakeLists.txt` and 90 release assets) reveals constraints that directly shape the SmoothLLM adapter and packaging design:

1. **Per-model-geometry compiled binaries:** `engine/CMakeLists.txt:14` uses `-DSTRATA_GEOMETRY=<name>` (default `flash_next`) to compile separate model-specific binaries rather than one universal server:
   - `strata-engine` (`flash_next`), `strata-q4-lite` (`q4_lite`), `strata-hy4`, `strata-inkling`, `strata-ling32`, plus `strata-control`.
2. **Backend multiplication:** Upstream Linux `x86_64` tarballs multiply geometries across 7 backend targets (`cuda-cuda12`, `cuda-cuda13`, `hip-rx7900`, `hip-rx9070`, `hip-rx6000`, `hip-halo`, `sycl`, plus generic `hip` for `ling32`).
3. **Hard hardware and backend guards (`engine/CMakeLists.txt`):**
   - **CUDA minimum architecture (line 9):** Requires `sm_80` or newer (Ampere/Ada/Blackwell; refuses older Turing/Volta GPUs).
   - **Mutually exclusive AMD wave32 vs. wave64 builds (lines 103–110):**
     - `STRATA_HIP_GFX906` compiles CUDA `.cu` sources through a wave64 HIP compatibility layer (`STRATA_ENABLE_CUDA=ON`, `STRATA_ENABLE_HIP=OFF`).
     - `STRATA_ENABLE_HIP` builds the wave32 RDNA backend (`gfx1100`, `gfx1201`; `gfx1012`/`gfx1030` unvalidated).
     - Line 106 enforces `FATAL_ERROR "STRATA_HIP_GFX906 and STRATA_ENABLE_HIP are separate backends; enable only one"`.
   - **Mutually exclusive SYCL backend (line 33):** Cannot coexist in one build with CUDA or HIP.
4. **Adapter implication:** The Strata adapter must dispatch to the exact geometry binary and backend package matching both the model architecture and target GPU family, and **must explicitly reject mixed `gfx906` + `gfx1100` single-instance plans** (independent per-architecture instances on separate GPUs remain possible once each target is qualified).

---

## 3. Heterogeneous AMD (`gfx1100` + `gfx906`) Stack and Blocker Audit

### 3.1 AMD ROCm 10.2 Debian 13 Repository vs. Upstream `ROCm/TheRock`

Direct inspection of AMD's live Debian 13 repository (`https://stable.repo.amd.com/rocm/core/packages/debian13/dists/stable/main/binary-amd64/Packages.gz`) on 2026-12-17 confirms:

- **Available `amdrocm-core-sdk10.2-*` targets:** `gfx908`, `gfx90a`, `gfx942`, `gfx950`, `gfx1010–1012`, `gfx1030–1036`, `gfx1100–1103`, `gfx1150–1153`, `gfx1200`, `gfx1201`, `gfx1250`.
- **Missing target:** **Zero `gfx906` packages exist** in AMD's Debian 13 ROCm 10.2 repository.

Direct inspection of `ROCm/TheRock` at commit `1a6e9b33a756` (`cmake/therock_amdgpu_targets.cmake`) confirms:

- **`gfx906` remains a first-class TheRock target:**
  ```cmake
  therock_add_amdgpu_target(gfx906 "Radeon VII / MI50 CDNA" FAMILY dgpu-all gfx906-dgpu
    EXCLUDE_TARGET_PROJECTS
      hipBLASLt
      hipSPARSELt
      composable_kernel
      rocWMMA
      hipTensor
      rocprofiler-compute
  )
  ```
- **`gfx1100` target definition:** Excludes only `hipSPARSELt` and `rocprofiler-compute`.
- **Operational conclusion:** Core HIP runtime, ROCr, LLVM/clang, rocBLAS, Tensile, and RCCL are still buildable for `gfx906` from upstream `ROCm/TheRock` alongside `gfx1100`, without `HSA_OVERRIDE_GFX_VERSION` spoofing or replacing the qualified production ROCm 10.2 tuple (`0.1-gfx1100.json`). An isolated experimental TheRock package variant is the clean Stage A path ([ADR-0006](adr/0006-heterogeneous-amd-radiance-qualification.md)).

### 3.2 Exact Radiance `2.10.1` Heterogeneous Infrastructure and Blockers

Audit of `StillDeadcode/radiance` (`fb0b4a3cfdf4`) shows that **MI50 kernels and expert placement scaffolding already exist upstream**, narrowing M5 engineering scope to three concrete blockers:

- **Already present upstream:**
  - `libv20/` contains **30 files (20 `.hip` kernels)** for `gfx906`: paged/dense attention (`v20_attn_paged.hip`, `v20_attn_dense.hip`), GDN decode/prefill (`v20_gdn_decode.hip`, `v20_gdn_prefill.hip`), MoE (`v20_moe.hip`), quantized GEMMs (`v20_gemm_w8a8.hip`, `v20_gemm_w4a8.hip`, `v20_gemm_w2a8.hip`, `v20_gemm_iqr.hip`, `v20_gemm_mxfp4.hip`, `v20_gemm_bf16.hip`, `v20_gemm_fp8.hip`), collectives (`v20_collectives.hip`), Hadamard/i8g quantization, and vocab/logits kernels.
  - `core/place/` provides heat tracking, residency interfaces, staging, and expert movement.
- **Confirmed blockers for mixed `gfx1100` + `gfx906` in one inference instance:**
  1. **Single-family engine gate (`core/gpu_family.h`):** `gfx_family()` maps `gfx1100` -> `gfx110x` and omits `gfx906` (so `gfx_family_key()` returns `"gfx906"`), enforcing the documented invariant *"Chips of different families share no kernels at all, so they may not share an engine."*
  2. **Engine-wide plugin selection (`core/plugin/select.cpp`):** Constraint selection (`row_matches()`, `scan_rows()`, `fold_key()`) binds to a single engine-level `facts` (`Geometry`) and plugin hierarchy rather than per-rank device facts and per-rank plugin tables (`libr3d` on ranks 0–1, `libv20` on rank 2).
  3. **Coupled TP/EP execution topology:** `tp` currently couples trunk/attention and expert ranks symmetrically rather than supporting independent `TP=2` (2× RX 7900 XTX for trunk, KV, and hot experts) + `EP=3` (both XTXs + MI50 32 GiB for asymmetric routed experts) with device-side async dispatch/gather.

---

## 4. First-Class Aimee and `aimee-native` Integration Audit

Direct source inspection of `RakuenSoftware/aimee` and `RakuenSoftware/aimee-native` on 2026-12-17 establishes the exact integration contract captured in [ADR-0007](adr/0007-aimee-and-aimee-native-integration.md):

| Component | Upstream Repository | Verified Tag / Commit | License | Build / Runtime Shape |
|---|---|---|---|---|
| **Aimee** | `github.com/RakuenSoftware/aimee` | `v1.2.2` (`0fde75a39901`) | **AGPL-3.0-only** | Thin C CLI (`aimee`, zero DB linkage), Aimee Server (`:8743` mTLS API, `:8443` SmoothGUI `aimee-runtime-web`), PostgreSQL 18 / `pgvector`, `bekko-a25m` embedder |
| **Aimee Native** | `github.com/RakuenSoftware/aimee-native` | `2c1a756` | **AGPL-3.0-only** | Single Rust `1.98.1` launcher (`distribution/launcher`, binary `aimee-native`) serving all three P0 engines (`serve-radiance`, `serve-llamacpp`, `serve-strata`) |

### 4.1 Multi-Engine Coverage and `SUPPORTED_MODELS` Registry

- **All three SmoothLLM P0 engines are already supported in one `aimee-native` binary:**
  - **Radiance (`serve-radiance`):** Native KV/recurrent banks (`/v1/native/banks`, `native_bank_id`, per-model LRU of 8 warm banks), static Slot 0 (Persona/Role) + Slot 1 (Native CLI Tool Bank via `/v1/native/tools` + `aimee_cli` + hybrid `runtime_read` loop) and ephemeral Slot 2 (Memory/Prefetch) within a configurable `16,384`-token ceiling.
  - **`llama.cpp` (`serve-llamacpp`):** Unmodified `llama-server --slot-save-path <dir>` using deterministic `<bank_id>.bin` KV + recurrent slot snapshots (`/slots/{id}?action=save|restore`, `id_slot`, `cache_prompt: true`).
  - **Strata (`serve-strata`):** Automatic prefix-cache bridge (`PrefixCacheEngine` / `STRATA_PROFILE`) leveraging Strata's memory and disk prefix cache.
- **Six canonical supported models (`distribution/launcher/src/engine/mod.rs:35-42`):**
  - `gemma4-e2b`, `gemma4-e4b`, `gemma4-12b`, `gemma4-26b`, `qwen3-8-27b`, and `qwen4-35b-a3b`.
- **Default-on model install UX:** Whenever an operator installs or deploys any supported model in SmoothGUI (`/models` or `/deployments`), SmoothLLM automatically matches checkpoint metadata against the installed `SUPPORTED_MODELS` registry and presents a single **`Enable Aimee Native`** checkbox **checked ON by default**, wiring the engine's required flags (`prefix-cache-mib` / `checkpoint-policy` / `checkpoint-slots` for Radiance, `--slot-save-path` for `llama.cpp`, prefix cache for Strata), systemd ordering (`smoothllm-aimee-native@<id>.service`), resource budgets, and `smoothllm-sleepd` drain/stop order automatically.

### 4.2 First-Class Packaging and mTLS Security Boundary

- **SmoothAPT packages (`AGPL-3.0-only`):** `smoothllm-aimee-cli`, `smoothllm-aimee-server`, and `smoothllm-aimee-native` are installed by default in the SmoothLLM appliance flavor / ISO while remaining independently removable on minimal compute-only installs ([ADR-0003](adr/0003-native-engine-packaging-and-runtimes.md), [ADR-0007](adr/0007-aimee-and-aimee-native-integration.md)).
- **Fail-closed authority preserved:** `aimee-native` authenticates to local or remote Aimee Server via live owner-only (`0600`, non-symlink) mTLS profile files owned by the `smoothllm-aimee-native` service user under `/var/lib/smoothllm/aimee-client/`. `smoothllm-admin`'s SQLite database stores only non-secret enrollment metadata (mode, endpoint hostname, profile path, health status), and `aimee-native` returns HTTP `503` if Aimee denies authority or goes unreachable.

---

## 5. M0 Exit Gate Verification and Schedule Re-Estimation

| M0 Exit Criterion | Artifact / Evidence | Status |
|---|---|---|
| SmoothLLM backend, API, systemd, nginx, Radiance & packaging audit | Section 1 above; 102/102 tests verified | Complete |
| Cross-product SmoothNAS / SmoothRouter / SmoothLLM UI & SmoothGUI audit | [M0-GUI-AUDIT.md](M0-GUI-AUDIT.md) | Complete |
| Rendered reference screenshots (light/dark, desktop/mobile, fixtures only) | `docs/assets/m0-gui-reference/` (17 PNGs, 1.12 MiB) | Complete |
| Upstream engine capability, license & build audit | Section 2 above (`llama.cpp v1.2.0`, `Radiance 2.10.1`, `Strata v0.2.33`) | Complete |
| Heterogeneous AMD ROCm/TheRock & Radiance blocker audit | Section 3 above + [ADR-0006](adr/0006-heterogeneous-amd-radiance-qualification.md) | Complete |
| First-class Aimee & default-on `aimee-native` integration audit | Section 4 above + [ADR-0007](adr/0007-aimee-and-aimee-native-integration.md) | Complete |
| Foundational ADRs (management, adapters, packaging, scheduling, GUI, AMD, Aimee) | [ADR-0001](adr/0001-management-daemon-state-and-auth.md) through [ADR-0007](adr/0007-aimee-and-aimee-native-integration.md) | Complete |

### Post-M0 Planning Adjustments

1. **Pre-M1 prerequisite in `smoothgui`:** Commit and tag the uncommitted `0.13.0` blue-slate token changes in `RakuenSoftware/smoothgui` (currently `0.12.3` on `origin/main`) and mirror the canonical ecosystem design spec before adding new shared primitives (`OperationCenter`, `ResourceMeter`, `LogViewer`) or fixing the mobile `AppShell` sidebar width.
2. **Strata packaging complexity:** Strata's geometry × backend binary matrix (`5 geometries × 7 Linux backends`) requires a modular subpackage split (`smoothllm-backend-strata-core` + geometry/backend packages) rather than a single monolithic `.deb`, so M1 packaging should prioritize `llama.cpp`, `Radiance`, and Strata's primary `flash_next` + `q4_lite` targets on `hip-rx7900` and `cuda13` first, expanding geometry packages cleanly via the same template.
3. **First-class Aimee & `aimee-native` packaging in M1/M2:** Package `smoothllm-aimee-cli`, `smoothllm-aimee-server`, and `smoothllm-aimee-native` (`AGPL-3.0-only`) in M1 alongside the three inference engines so M2 adapters and M3 model-install flows ship the default-on **`Enable Aimee Native`** checkbox from day one without retrofitting systemd units, sleep/wake order, or mTLS profile paths.
4. **Heterogeneous AMD de-risking:** Because Radiance `2.10.1` already ships 20 `libv20` `.hip` kernels and `core/place/`, M5 Stage B software prototyping (per-rank plugin selection + asymmetric mock VRAM budgets on dual XTX) can start immediately in parallel with M1 while awaiting physical MI50 arrival and TheRock `gfx906` build validation.
