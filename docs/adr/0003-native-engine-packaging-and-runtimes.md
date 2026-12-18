# ADR-0003: Native Engine Packaging, UI Bundle Split, and Runtime Isolation

- **Status:** Accepted (2026-12-17, M0)
- **Deciders:** SmoothLLM Platform Engineering
- **Related:** [INFERENCE-PLATFORM.md](../INFERENCE-PLATFORM.md), [M0-AUDIT.md](../M0-AUDIT.md), [CHANNELS.md](../CHANNELS.md), [ADR-0007](0007-aimee-and-aimee-native-integration.md)

## Context

SmoothLLM currently ships three `Architecture: all` packages from `debian/control` (`smoothllm-tools`, `smoothllm-tuned-profiles`, `smoothllm-apt-config`) plus three vendor APT channel packages from `packaging/build.sh` (`smoothllm-rocm-repo`, `smoothllm-cuda-repo`, `smoothllm-mesa-backports`), all attested via Sigstore in `.github/workflows/release.yml` and ingested by `smoothapt` into `public/smoothllm`.

Four concrete packaging gaps were identified in M0:
1. `debian/smoothllm-tools.install` currently packages the zero-Node fallback `ui/` into `/usr/share/smoothllm/ui` instead of building and shipping compiled SmoothGUI (`ui-smoothgui/dist`).
2. None of the three accepted engines (`llama.cpp`, `Radiance`, `Strata`) have reproducible native Debian packages yet, and Strata's `5 geometries × 7 Linux backends` matrix cannot be bundled into one monolithic package without bloating downloads or conflicting runtime dependencies.
3. AMD's Debian 13 ROCm 10.2 repository omits `gfx906`, while `ROCm/TheRock` still defines `gfx906` as a buildable target ([M0-AUDIT.md §3](../M0-AUDIT.md#3-heterogeneous-amd-gfx1100--gfx906-stack-and-blocker-audit)).
4. **Aimee** (`RakuenSoftware/aimee`, `AGPL-3.0-only`) and **Aimee Native** (`RakuenSoftware/aimee-native`, `AGPL-3.0-only`) are not yet packaged in SmoothAPT or installed by `iso/post-install.sh` as first-class citizens of SmoothLLM ([ADR-0007](0007-aimee-and-aimee-native-integration.md)).

## Decision

### 1. Package Layout in SmoothAPT (`public/smoothllm`)

Keep minimal qualified OS installs engine-optional while installing the full SmoothLLM appliance stack (including `smoothllm-ui`, `smoothllm-aimee-cli`, `smoothllm-aimee-server`, and `smoothllm-aimee-native`) by default via the SmoothLLM ISO installer / appliance metapackage. Operators can inspect, install, upgrade, and roll back any engine or Aimee package from SmoothGUI or `apt`.

| Package | Arch | License | Responsibility | Dependencies / Notes |
|---|---|---|---|---|
| `smoothllm-tools` | `all` | SmoothLLM | `smoothllm-{admin,hostctl,diag,bench,power,wake}`, adapters, tuples, suites, fallback UI at `/usr/share/smoothllm/ui-fallback` | Zero third-party Python deps; `Recommends: smoothllm-ui` |
| `smoothllm-ui` | `all` | SmoothLLM / AGPL-3.0-only (`@rakuensoftware/smoothgui`) | Compiled `@rakuensoftware/smoothgui` Vite bundle installed at `/usr/share/smoothllm/ui` | Built reproducibly in CI from pinned `ui-smoothgui/package-lock.json` and tagged SmoothGUI release |
| `smoothllm-aimee-cli` | `amd64` | `AGPL-3.0-only` | Pinned `aimee` thin C CLI (`/usr/bin/aimee`) for enrollment, MCP, and hooks | Zero DB linkage; ships exact source URL, `LICENSE`, `NOTICE` |
| `smoothllm-aimee-server` | `amd64` | `AGPL-3.0-only` | First-class local Aimee Server appliance integration (Server + PostgreSQL 18/`pgvector` + `bekko-a25m` embedder, optional LUKS2 opt-in, systemd units) | Installed by default on SmoothLLM appliance; independently removable when using a remote Aimee host |
| `smoothllm-aimee-native` | `amd64` | `AGPL-3.0-only` | Pinned Rust `aimee-native` multi-engine launcher (`/usr/bin/aimee-native`), `smoothllm-aimee-native@.service`, `SUPPORTED_MODELS` manifest | Single binary serving Radiance, `llama.cpp`, and Strata; installed by default on SmoothLLM appliance |
| `smoothllm-backend-llamacpp` | `amd64` | `MIT` | Pinned `llama-server`, `llama-bench`, `llama-cli` + CPU ISA `libggml-cpu-*.so` (`GGML_BACKEND_DL=ON`) | Base CPU package; runtime GPU backends split below |
| `smoothllm-backend-llamacpp-{vulkan,hip,cuda,sycl}` | `amd64` | `MIT` | Individual `libggml-{vulkan,hip,cuda,sycl}.so` backend plugins | Depend strictly on matching pinned runtime package (default `smoothllm-rocm-therock` for HIP, `cuda-cudart-13-5`, Mesa Vulkan) |
| `smoothllm-backend-radiance` | `amd64` | `Apache-2.0` | Pinned `RakuenSoftware/smooth-radiance` core binary, `rad-convert`/`rad-info`/`rad-yaml` tools, `architectures/*.so`, `kernels/libavx.so`, `kernels/libquant.so` | Base engine + CPU/quantizer plugins; GPU kernel plugins split below |
| `smoothllm-backend-radiance-{r3d,r4d,r2d,halo,v20,cdna}` | `amd64` | `Apache-2.0` | Architecture-specific `smooth-radiance` kernel `.so` plugins under `kernels/` (`libr3d`, `libr4d`, `libr2d`, `libhalo`, `libv20`, `libcdna`) | Matched to default `smoothllm-rocm-therock` + matching `smoothllm-rocm-therock-<arch>` package |
| `smoothllm-backend-strata` | `amd64` | `MIT` | `strata-control` + shared metadata/manifests + adapter discovery registry | Base control package |
| `smoothllm-backend-strata-<geometry>-<backend>` | `amd64` | `MIT` | Geometry-specific compiled binary (e.g., `flashnext-hip-rx7900`, `flashnext-hip-gfx906`, `flashnext-cuda13`, `q4lite-hip-rx7900`, `q4lite-cuda13`, `hy4-*`, `inkling-*`, `ling32-*`) | Isolates mutually exclusive CUDA/HIP/SYCL/gfx906 builds cleanly on disk under `/usr/lib/smoothllm/strata/` |
| `smoothllm-rocm-therock` *(default ROCm)* | `amd64` | Upstream ROCm/LLVM open-source licenses | Default SmoothLLM ROCm/TheRock base runtime (ROCr, HIP, LLVM/clang, rocminfo, RCCL) under `/opt/smoothllm/therock/` | Never overwrites `/opt/rocm` or system `ld.so.conf`; scoped via per-service `RPATH`/env |
| `smoothllm-rocm-therock-{gfx906,gfx1100,gfx1201,gfx1151,gfx1030,gfx90a,gfx942}` *(default ROCm targets)* | `amd64` | Upstream ROCm/LLVM open-source licenses | Per-architecture TheRock device code objects and math libraries under `/opt/smoothllm/therock/` | Depend on `smoothllm-rocm-therock (= ${binary:Version})`; natively supports MI50 (`gfx906`) and all modern RDNA/CDNA targets |

### 2. Runtime Isolation and Preservation of Qualified Tuples

- **No global environment overrides:** Never modify `/etc/ld.so.conf.d/` or global `LD_LIBRARY_PATH` / `HSA_OVERRIDE_GFX_VERSION` for engine-specific runtimes. Each systemd deployment unit sets explicit `RPATH` or unit-scoped library paths only where an isolated runtime variant (such as experimental TheRock `gfx906`) is explicitly selected.
- **Default TheRock ROCm + legacy ROCm 10.2 compatibility lane:** SmoothLLM defaults to `smoothllm-rocm-therock` + per-arch target packages (`tuples/0.5-amd-therock.json`) under `/opt/smoothllm/therock` for all AMD GPUs including MI50 (`gfx906`). Legacy `tuples/0.1-gfx1100.json` and `smoothllm-rocm-repo` (AMD Debian 13 ROCm 10.2) remain preserved as an optional compatibility lane.
- **Promotion stages:** Use existing `smoothapt` release/prerelease promotion and tuple `tier` (`experimental` -> `candidate` -> `qualified`) rather than unreviewed parallel APT suites. Unattended driver/kernel upgrades remain blocked by `90-smoothllm-pins.pref`.

### 3. Reproducibility, Provenance, and Licensing

- Every backend and Aimee build pins exact upstream Git tag + commit SHA, compiler/toolchain versions (including Rust `1.98.1` for `aimee-native`), CMake/Cargo flags, and target GPU architectures in versioned build manifests (`packaging/backends/<component>.json`).
- CI publishes `SHA256SUMS`, Sigstore build-provenance attestations (`actions/attest-build-provenance@v2`), and per-package `/usr/share/doc/<pkg>/copyright` + `NOTICE` + SPDX SBOM metadata.
- **License boundaries:**
  - `llama.cpp` (`MIT`), `Radiance` (`Apache-2.0`, retain upstream `NOTICE`), and `Strata` (`MIT`, retain upstream `notices/`) are freely redistributable as compiled binaries.
  - `aimee`, `aimee-native`, and `@rakuensoftware/smoothgui` are **`AGPL-3.0-only`**: every binary package ships in its own `.deb` with exact corresponding source reference/tag, `LICENSE`, and `THIRD_PARTY_NOTICES.md`.
  - Vendor CUDA and ROCm runtime components remain sourced directly from signed upstream vendor repositories via `smoothllm-cuda-repo` and `smoothllm-rocm-repo` unless explicitly audited for redistribution (e.g. open-source components built from `ROCm/TheRock`).
- **Reversibility:** Keep at least the previous version of backend and Aimee packages in SmoothAPT and record pre-upgrade package/config snapshots in SQLite so SmoothGUI can roll back engine binaries, `aimee-native`, configs, and derived artifact links atomically.

## Consequences

- `smoothllm-tools` stays `Architecture: all` and fast to build, while native C++/HIP/CUDA/Rust builds run in dedicated reproducible CI jobs (caching build toolchains cleanly).
- Shipping `smoothllm-ui` fixes the M0 packaging defect where Debian installs received the zero-Node fallback instead of SmoothGUI, while preserving `/usr/share/smoothllm/ui-fallback` for recovery.
- Installing `smoothllm-aimee-{cli,server,native}` by default in the SmoothLLM ISO / appliance flavor makes Aimee and default-on `aimee-native` work out of the box without forcing them onto minimal compute-only package installs.
- Splitting Strata by `<geometry>-<backend>` avoids hundreds of megabytes of unneeded GPU binaries per host and prevents mutually exclusive HIP wave32 / wave64 / CUDA builds from colliding.

## Verification

- Every backend and Aimee package passes `dpkg-deb` lint, `scripts/verify-apt-closure.sh` against Debian Trixie + pinned vendor repos, clean install/upgrade/downgrade/remove checks, license/notice presence checks, and software smoke tests (`--version` / `--help` / `aimee-native doctor` / adapter `probe_installation`).
- `smoothllm-ui` build verifies `npm ci && npm run typecheck && npm run build` with zero uncommitted vendor drift.
