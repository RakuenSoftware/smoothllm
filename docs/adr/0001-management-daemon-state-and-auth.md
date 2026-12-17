# ADR-0001: Management Daemon Boundary, Durable SQLite State, and Auth/Security

- **Status:** Accepted (2026-12-17, M0)
- **Deciders:** SmoothLLM Platform Engineering
- **Related:** [INFERENCE-PLATFORM.md](../INFERENCE-PLATFORM.md), [M0-AUDIT.md](../M0-AUDIT.md), [ADR-0007](0007-aimee-and-aimee-native-integration.md)

## Context

`smoothllm-admin` (`src/smoothllm/admin_api.py`) is a Python 3.11+ stdlib `ThreadingHTTPServer` bound to `127.0.0.1:8420` behind nginx TLS (`packaging/nginx/smoothllm-admin.conf`), currently exposing 25 endpoints with zero third-party dependencies (`pyproject.toml` `dependencies = []`). Today it runs as `root` under `smoothllm-admin.service`, persists no relational state, authenticates only via an optional static `--auth-token` Bearer header, and proxies through nginx with a fixed `proxy_read_timeout 30s`.

The managed inference platform requires durable state (models, artifacts, deployments, reservations, jobs, schedules, benchmarks, events, and Aimee/`aimee-native` bridge metadata), browser authentication compatible with SmoothGUI's `AuthProvider`/`LoginPage`, incremental streaming/polling for long-running operations, and strict privilege isolation between untrusted artifact handling and privileged host mutations.

## Decision

### 1. Extend `smoothllm-admin` In-Place; Split Only at Privilege or Data-Plane Boundaries

- Keep `smoothllm-admin` as the single logical management control plane on `127.0.0.1:8420`, preserving all 25 existing `/api/v1/*` endpoints, `--allow-mutations`, headless CLI parity, and stdlib-first architecture.
- **Privilege separation:** Move `smoothllm-admin` to a dedicated unprivileged service user (`smoothllm-admin`, member of `render` for read-only GPU telemetry) and isolate allowlisted host mutations (`systemctl` on `smoothllm-deploy@*.service`, `smoothllm-aimee-native@*.service`, `smoothllm-aimee-server.service`, `radiance.service`, `smoothllm-sleepd.service`; `tuned-adm`; `ethtool`; `systemd-networkd` config writes; sysfs AMD DPM writes; `apt-get` on signed SmoothAPT backend and Aimee packages) behind a small constrained helper (`smoothllm-hostctl` over a root-owned local UNIX socket `/run/smoothllm/hostctl.sock`, `0660`, verified via `SO_PEERCRED`). No shell interpolation or arbitrary unit/path arguments are accepted.
- **Artifact/conversion isolation:** Run model downloads and engine conversions (`RAD`, Strata pack preparation) as unprivileged child jobs (transient systemd scopes or isolated subprocesses with memory/CPU/disk guards and no write access to `/etc/smoothllm`).
- **Token data-plane separation:** Keep the optional OpenAI-compatible managed inference gateway and `aimee-native` HTTP bridges out of `smoothllm-admin`'s HTTP server thread pool. Route inference traffic directly to engine ports, `aimee-native` bridge listeners, or a dedicated streaming proxy (nginx upstream / lightweight async gateway) with `proxy_buffering off` so the management API is never in the per-token path.
- **Systemd runtime path fix:** Add `RuntimeDirectory=smoothllm` to `smoothllm-admin.service` and store transient runtime state (including `amd-dpm-state.json`, `sleep-inhibit.json`, and `hostctl.sock`) under `/run/smoothllm/` so `ProtectSystem=strict` and `ReadOnlyPaths=/` remain unbroken.

### 2. Durable State Store: Python Stdlib SQLite (`WAL` Mode)

- Store management state in `/var/lib/smoothllm/state.db` (leveraging the existing `StateDirectory=smoothllm` in `smoothllm-admin.service`), using Python stdlib `sqlite3` in `WAL` mode (`PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;`) with forward-only numbered schema migrations (`schema_migrations` table) and pre-migration backups.
- **Core tables:**
  - `models` (content-addressed ID, source URI/revision, license, architecture, tokenizer/template metadata, `aimee_native_adapter_id` if supported, local path, SHA-256 manifest, size bytes)
  - `artifacts` (derived artifact ID, parent model ID, engine, cache key `[source_hashes, converter_version, quant, target_arch, options]`, refcount, state, disk bytes)
  - `deployments` (desired state: ID, alias, model/artifact ID, engine/version, validated config JSON including `aimee_native` toggle/policy, device pool by stable PCI BDF/UUID, priority, startup/wake policy, desired_state, revision)
  - `deployment_revisions` (immutable config snapshots enabling one-click rollback)
  - `deployment_runtime` (observed state: systemd unit, PID, actual VRAM/RAM bytes, readiness, health timestamp, bound `aimee-native` unit/health, reconciled independently from `deployments`)
  - `aimee_enrollment` (enrollment mode `local|remote`, endpoint hostname, profile directory path, status, last verified timestamp — **never** stores private keys, client certificates, bearer tokens, or Aimee memory records; those stay strictly in owner-only `0600` files owned by `smoothllm-aimee-native` per [ADR-0007](0007-aimee-and-aimee-native-integration.md))
  - `reservations` (deployment ID, stable device ID, reserved VRAM/RAM bytes, lease state)
  - `operations` (persisted job ID, kind, target ID, state `queued|running|cancelling|succeeded|failed|cancelled`, progress counters, error code/summary, redacted log path, started/updated/finished timestamps)
  - `schedules` (ID, deployment ID, kind `startup|on_demand|window`, cron/window spec, explicit IANA timezone, missed-event policy, enabled)
  - `capabilities_cache` (engine, binary SHA-256, runtime tuple hash, capabilities JSON, qualification tier, checked_at)
  - `benchmarks` & `audit_events` (append-only audit log of all mutations, actor, source, dry_run flag, outcome)
- **Restart reconciliation:** On startup, `smoothllm-admin` reloads desired intents from SQLite, queries `systemd` / live processes to refresh `deployment_runtime`, marks any interrupted in-flight `running` jobs as `failed` (with recoverable state and partial-staging cleanup), and reconciles reservations against live GPU memory before admitting new deployments.

### 3. Authentication, Sessions, and Nginx Streaming

- **Dual auth model on `/api/v1/*`:**
  1. **Automation / CLI:** Retain `Authorization: Bearer <token>` (supporting multiple named, revocable, hashed API tokens stored in SQLite + legacy `--auth-token` compatibility).
  2. **Browser / SmoothGUI:** Add `/api/v1/auth/login`, `/api/v1/auth/logout`, `/api/v1/auth/me`, and `/api/v1/auth/password` issuing `HttpOnly; Secure; SameSite=Strict` session cookies backed by random server-side session tokens in SQLite (with configurable idle timeout, default 30 min, matching SmoothNAS/SmoothRouter `AuthProvider` + `LoginPage`). Enforce CSRF protection via `SameSite=Strict` plus `X-SmoothLLM-CSRF` header verification on cookie-authenticated mutations.
- **Default security posture:** Never expose a passwordless LAN management surface. Keep `--allow-mutations` as an explicit daemon-level kill switch and surface read-only state clearly in the UI.
- **Nginx streaming updates:** Split `/api/v1/events` and `/api/v1/operations/*/logs` into a dedicated nginx `location` with `proxy_buffering off`, `proxy_cache off`, `chunked_transfer_encoding on`, and `proxy_read_timeout 3600s`, keeping standard `30s` timeouts for synchronous API routes.

## Consequences

- Zero new third-party Python dependencies are required for durable state, transactions, or authentication.
- Existing CLI workflows, `127.0.0.1:8420` loopback binding, and all 25 `/api/v1/*` routes remain backward-compatible.
- Separating `smoothllm-hostctl` adds one small local RPC boundary to test, but eliminates running HTTP parsing, Hugging Face downloads, and model converters as `root`.
- Storing only enrollment path/health metadata in SQLite preserves Aimee's strict `0600` mTLS ownership boundary.

## Verification

- Unit tests cover SQLite schema migration/rollback, crash-restart reconciliation, duplicate-start prevention, Bearer + cookie auth, CSRF rejection, `--allow-mutations` enforcement, and zero secret storage in `aimee_enrollment`.
- Integration tests verify `smoothllm-hostctl` rejects non-allowlisted units, path traversal, and shell metacharacters.
