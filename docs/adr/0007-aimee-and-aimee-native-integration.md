# ADR-0007: First-Class Aimee Installation and Default-On `aimee-native` Model Integration

- **Status:** Accepted (2026-12-17, M0)
- **Deciders:** SmoothLLM Platform Engineering
- **Related:** [INFERENCE-PLATFORM.md](../INFERENCE-PLATFORM.md), [GUI-DESIGN.md](../GUI-DESIGN.md), [M0-AUDIT.md](../M0-AUDIT.md), [ADR-0001](0001-management-daemon-state-and-auth.md), [ADR-0002](0002-engine-adapter-capability-contract.md), [ADR-0003](0003-native-engine-packaging-and-runtimes.md), [ADR-0004](0004-scheduling-resource-planning-and-power.md)

## Context

[Aimee](https://github.com/RakuenSoftware/aimee) (`v1.2.2`, `AGPL-3.0-only`) is the persistent AI working environment runtime (governed memory, code intelligence, Vault, delegates, workflows, and SmoothGUI browser interface), and [Aimee Native](https://github.com/RakuenSoftware/aimee-native) (commit `2c1a756`, `AGPL-3.0-only`) delivers Aimee-authorized memory and native CLI tool banks directly into local inference engines as model-native KV/recurrent state rather than prompt text.

M0 source inspection of both repositories established that:
1. `aimee-native` ships a **single Rust multi-engine launcher** (`distribution/launcher`, Rust `1.98.1`, binary `aimee-native`) supporting **all three SmoothLLM P0 engines** out of the box:
   - **Radiance (`serve-radiance`):** Named native banks (`/v1/native/banks`, `native_bank_id`), per-model LRU of 8 warm banks, static Slot 0 (Persona/Role) + Slot 1 (Native CLI Tool Bank via `POST /v1/native/tools` + hybrid `runtime_read` loop + `aimee_cli` tool) and ephemeral Slot 2 (Memory/Prefetch) within a configurable `16,384`-token native ceiling.
   - **`llama.cpp` (`serve-llamacpp`):** Unmodified `llama-server --slot-save-path <dir>` using deterministic `<bank_id>.bin` KV + recurrent slot snapshots (`/slots/{id}?action=save|restore`), `id_slot`, and `cache_prompt: true`.
   - **Strata (`serve-strata`):** Automatic prefix-cache bridge (`PrefixCacheEngine` / `STRATA_PROFILE`) leveraging Strata's memory and disk prefix cache.
2. `aimee-native` supports **six canonical models** (`SUPPORTED_MODELS` in `distribution/launcher/src/engine/mod.rs:35-42`): `gemma4-e2b`, `gemma4-e4b`, `gemma4-12b`, `gemma4-26b`, `qwen3-8-27b`, and `qwen4-35b-a3b`.
3. SmoothLLM's power configuration (`packaging/power/power.json`) already anticipates `aimee-native-radiance.service` alongside `radiance.service`, and `aimee` itself already adopts `@rakuensoftware/smoothgui` for `aimee-runtime-web`.

Requiring operators to manually compile `aimee-native`, hand-enroll mTLS profiles, or hand-edit `prefix-cache-mib`, `checkpoint-policy`, or `--slot-save-path` flags contradicts SmoothLLM's single-pane native appliance goal.

## Decision

### 1. Install Aimee and `aimee-native` as First-Class Citizens of SmoothLLM

- **First-class SmoothAPT packages (clean `AGPL-3.0-only` boundary):**
  - Package pinned, signed builds in SmoothAPT (`public/smoothllm`, Sigstore attested) while keeping `AGPL-3.0-only` components cleanly separated from `smoothllm-tools` and shipping exact corresponding source links, `LICENSE`, and `THIRD_PARTY_NOTICES.md` under `/usr/share/doc/<pkg>/`:
    - `smoothllm-aimee-cli` (`amd64`, thin `aimee` C CLI binary `/usr/bin/aimee`, zero DB linkage)
    - `smoothllm-aimee-server` (`amd64`, first-class local Aimee Server deployment tooling, systemd integration, PostgreSQL 18 / `pgvector` + `bekko-a25m` embedder orchestration preserving Aimee's immutable role, Vault ownership, and optional LUKS2 opt-in)
    - `smoothllm-aimee-native` (`amd64`, Rust `aimee-native` multi-engine launcher binary `/usr/bin/aimee-native`, systemd template `smoothllm-aimee-native@.service`, and `SUPPORTED_MODELS` manifest)
  - Include `smoothllm-aimee-cli`, `smoothllm-aimee-native`, and the default local Aimee Server appliance stack in the standard SmoothLLM installation (`iso/post-install.sh` / appliance metapackage), while keeping every package independently upgradeable, inspectable, and removable without breaking minimal compute-only installs.
- **Two supported Aimee authority topologies (both managed from SmoothGUI `/aimee`):**
  1. **Local appliance Aimee Server (default):** Installed and started on the SmoothLLM host (`:8743` mTLS API, `:8443` SmoothGUI web UI), with automated first-boot local thin-client enrollment for the `smoothllm-aimee-native` service account.
  2. **Remote Aimee Server / shared KB:** Operators running Aimee on SmoothNAS or another host can enroll SmoothLLM against `https://<aimee-host>:8743` directly from SmoothGUI using a single-use enrollment invitation (secret never logged or persisted in SQLite).
- **Strict security and authority boundary (non-negotiable):**
  - Preserve Aimee's enrolled mTLS contract verbatim: `aimee-native` reads live owner-only (`0600`, regular non-symlink) profile files (`remote.conf`, `tls/client.crt`, `tls/client.key`, `remote-ca.pem`) owned by the dedicated `smoothllm-aimee-native` service user under `/var/lib/smoothllm/aimee-client/`.
  - `smoothllm-admin`'s SQLite database stores **only** enrollment metadata (profile path, endpoint hostname, enrollment state, health timestamp), never private keys, bearer tokens, or memory payloads.
  - **Fail-closed guarantee preserved:** If Aimee denies authority or goes unreachable, `aimee-native` returns HTTP **503** and never serves stale native banks. Unmanaged/direct engine ports remain available when explicitly configured by the operator.

### 2. Single Default-On Checkbox for `aimee-native` on Supported Models

- **Automatic model-support detection (no brittle filename guessing):**
  - Each engine adapter's `inspect_model()` matches checkpoint metadata (Hugging Face `config.json` / GGUF / RAD architecture, layer topology, and canonical model family) against the installed `smoothllm-aimee-native` package's declared `SUPPORTED_MODELS` registry:
    - `gemma4-e2b` (Gemma4 E2B: Attention + shared KV)
    - `gemma4-e4b` (Gemma4 E4B: Attention + shared KV)
    - `gemma4-12b` (Gemma4 12B: Sliding + global Attention)
    - `gemma4-26b` (Gemma4 26B A4B: MoE Attention)
    - `qwen3-8-27b` (Qwen 3.8 27B: Hybrid Attention + Gated DeltaNet)
    - `qwen4-35b-a3b` (Qwen4 35B A3B: Hybrid MoE Attention + Gated DeltaNet + PLE)
- **Model Install & Deployment UX:**
  - Whenever an operator installs or deploys a supported model in SmoothGUI (`/models` install flow and `/deployments` creation/edit form), display a prominent single checkbox:
    - **`[x] Enable Aimee Native (native memory & CLI tool banks)`** (checked ON by default).
  - For unsupported models, render the checkbox unchecked and disabled with a plain-language reason (*"Aimee Native is currently supported for Gemma4 E2B/E4B/12B/26B, Qwen 3.8 27B, and Qwen4 35B A3B; standard inference will run without native memory banks."*).
  - Unchecking the box before install/deploy opts cleanly out to direct/gateway inference with zero extra services or cache overhead.
  - Power-user policy knobs (`--store all|user|kb`, `--limit-tokens 64..8192` default `6144`, `--native-tools` default ON, `--native-budget-tokens` default `16384`, `--no-warm-on-cold`) live inside the expandable **Advanced** disclosure so the happy path remains **one already-checked checkbox**.

### 3. Automatic Engine Configuration, Resource Accounting, and Lifecycle Wiring

```mermaid
flowchart LR
    Client["Client / IDE"] --> Bridge["aimee-native (serve-radiance / serve-llamacpp / serve-strata)"]
    Bridge -->|"mTLS (0600 profile, zero secrets in SQLite)"| Auth["Aimee Server (:8743)"]
    Auth -->|"Deny / Unreachable"| Fail["Fail Closed: HTTP 503 (never serve stale banks)"]
    Auth -->|"Authorized"| Banks["Slot 0 Persona + Slot 1 CLI Tools + Slot 2 Memory"]
    Banks --> Engine["smooth-radiance /v1/native/banks | llama.cpp --slot-save-path | Strata prefix cache"]
```

When `aimee_native.enabled = true` on a deployment, SmoothLLM automates the entire stack transparently (and displays every injected setting in the read-only effective config preview):

| Engine | Automatic Engine Config Injected | Managed `aimee-native` Bridge Subcommand | Resource Planner Accounting |
|---|---|---|---|
| **Radiance** | `prefix-cache-mib` (scaled 1024–4096 MiB by model tier); for hybrid DeltaNet models (`qwen3-8-27b`, `qwen4-35b-a3b`), adds `prefix-resume: nearest`, `checkpoint-policy: tip-only`, `checkpoint-slots: 32` | `serve-radiance` (supports one shared multi-model bridge across a Radiance Fleet or per-deployment `smoothllm-aimee-native@<id>.service`) | Adds `prefix-cache-mib` + recurrent checkpoint state bytes to per-device VRAM budget |
| **`llama.cpp`** | Provisions owner-only (`0700`) slot directory `/var/lib/smoothllm/aimee-native/slots/<id>` and injects `--slot-save-path` on `llama-server` | `serve-llamacpp --slot-id 0 --slot-save-dir <dir>` | Adds up to 8 LRU `.bin` slot snapshot bytes to staging/data disk budget |
| **Strata** | Enables Strata memory/disk prefix caching on the deployment's loopback upstream | `serve-strata --upstream-url http://127.0.0.1:<port>` | Adds prefix-cache RAM/disk budget to host resource plan |

- **Systemd & Sleep/Wake wiring:** `smoothllm-aimee-native@<id>.service` binds to `smoothllm-deploy@<id>.service` (`After=` / `BindsTo=`), waits for upstream engine readiness before opening its listener, and is stopped **before** its upstream engine by `smoothllm-sleepd` prior to S3 suspend ([ADR-0004](0004-scheduling-resource-planning-and-power.md)).
- **Endpoint routing & API Access (`/api-access`):** When enabled, the deployment's managed OpenAI endpoint routes through the `aimee-native` bridge (exposing `/v1/chat/completions` without memory text in `messages`, forwarding `X-Aimee-Persona`, `X-Aimee-Role`, and project/workspace/cwd context, and injecting `aimee_cli` when `native_tools` is on), while preserving optional direct-engine access on loopback/explicitly configured ports.
- **4-tier qualification honesty:** SmoothGUI and the capability API display each `(model, engine, aimee-native)` tuple's actual qualification tier, preserving `qwen4-35b-a3b` + `smooth-radiance` on dual RX 7900 XTX as `physically_qualified` while tagging untested model/engine pairs accurately as `package_built` or `software_verified` until bare-metal qualification passes.

## Consequences

- Operators get a complete, zero-CLI Aimee + SmoothLLM appliance out of the box: installing any supported Gemma4 or Qwen model automatically wires native memory banks, Slot 0/1/2 CLI tool banks, engine prefix/checkpoint flags, systemd ordering, and sleep/wake hooks via a single default-on checkbox.
- Keeping Aimee and `aimee-native` in dedicated `AGPL-3.0-only` SmoothAPT packages preserves crisp license compliance and independent upgrade/rollback cadence.
- Reusing `aimee-native`'s existing mTLS profile contract guarantees zero credential duplication in `smoothllm-admin` and preserves Aimee's fail-closed HTTP `503` security guarantee.

## Verification

- Adapter contract tests verify automatic `SUPPORTED_MODELS` detection, default-on `aimee_native` intent resolution, automatic injection of Radiance (`prefix-cache-mib` / `checkpoint-policy` / `checkpoint-slots`), `llama.cpp` (`--slot-save-path`), and Strata prefix-cache flags, and resource planner accounting.
- Frontend tests verify the `Enable Aimee Native` checkbox defaults to checked on all 6 supported models, disables with explanation on unsupported models, allows clean opt-out, and exposes Advanced overrides without cluttering the install dialog.
- Integration tests verify mTLS fail-closed HTTP `503` when Aimee is stopped/revoked, zero credentials stored in SQLite, and ordered `smoothllm-sleepd` stop/resume of `smoothllm-aimee-native@*` + `smoothllm-deploy@*`.

## Addendum (2026-12-27): Single-binary `aimee-embedded`, zero-HTTPS local UDS, Smoothinfer 3-slot bridge, 9 models, and `:8001` ingestion

Four updates extend the M0 baseline above:

- **Single-binary `aimee-embedded` and zero-HTTPS local UDS:** `aimee` `v1.3.1` (`a2013a488`) ships `/usr/bin/aimee-embedded` (server + thin client) listening on `/var/lib/aimee/aimee-http.sock` (`0660`, `/var/lib/aimee` `0710`, group `aimee`). `aimee-native` `v0.3.7-a2e924a` (`a2e924a`) connects directly over `unix:/var/lib/aimee/aimee-http.sock` via `AIMEE_EMBEDDED_SOCKET` or `/var/lib/smoothllm/aimee-native/config.json` with kernel `SO_PEERCRED` attestation and zero TLS handshake overhead on localhost, while keeping remote mTLS (`:8743`) fail-closed when a remote authority is enrolled.
- **Smoothinfer replaces Strata as the third managed engine:** `Smoothinfer` (`v0.1.0-b4d18a7`) and `aimee-native` (`v0.3.7-a2e924a`) pair `serve-smoothinfer` 3-slot banks (`/v1/native/banks`, `native_bank_id`) with `smoothinfer.service` and `aimee-native-smoothinfer.service`. `configure_smoothinfer()` auto-writes `/etc/default/aimee-native-smoothinfer` (including `AIMEE_EMBEDDED_SOCKET`) whenever the configured model matches a supported canonical adapter.
- **Canonical catalog expanded to 9 models and ports standardized:** `SUPPORTED_AIMEE_MODELS` now includes `muse-glimmer-1.5-30b`, `nemochonk-nano-95b`, and `inkling-2-mini` alongside the original 6 Gemma4 and Qwen models. Direct non-`aimee-native` inference defaults to `:8000`; `aimee-native` bridges default to `:8001` (`default_aimee_native_port(8000) -> 8001`).
- **Async `:8001` conversation ingestion into Embedded Aimee:** `AimeeNativePolicy.ingest_conversations` defaults to `true`, passing `--ingest-conversations` and `AIMEE_NATIVE_INGEST_CONVERSATIONS=1` to `:8001` bridges. Completed SSE, hybrid CLI tool-loop, and JSON turns enqueue onto a bounded non-blocking background worker that posts to `POST /v1/sessions/record_transcript` and `POST /v1/memory/store` (`store="user"`) over local UDS `/var/lib/aimee/aimee-http.sock` (or remote mTLS `:8743`), honoring `X-Aimee-Session`/`X-SmoothLLM-Session` and opt-out headers (`X-Aimee-Ingest: off`, `X-SmoothLLM-Skip-Ingest: 1`, `X-Aimee-Internal: 1`). `smoothllm-aimee-configure` pins `SYNTHESIS_ENDPOINT` to direct `:8000` so background memory extraction never loops back through `:8001`.
