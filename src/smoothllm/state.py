"""Durable SQLite state store and forward-only schema migrations for SmoothLLM.

Implements ADR-0001:
- Python stdlib sqlite3 in WAL mode with foreign_keys=ON and busy_timeout=5000
- Forward-only numbered schema migrations with pre-migration backup
- Strict zero-secret boundary for aimee_enrollment (stores only non-secret path/host/status)
- Crash/restart reconciliation for interrupted operations and stale runtime leases
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DEFAULT_STATE_DB_PATH = Path("/var/lib/smoothllm/state.db")

VALID_OPERATION_STATES = (
    "queued",
    "running",
    "cancelling",
    "succeeded",
    "failed",
    "cancelled",
)

VALID_DEPLOYMENT_STATES = (
    "draft",
    "validated",
    "queued",
    "preparing",
    "starting",
    "ready",
    "draining",
    "stopped",
    "failed",
)

_FORBIDDEN_ENROLLMENT_SECRET_KEYS = frozenset(
    {
        "private_key",
        "client_key",
        "client_cert",
        "certificate",
        "bearer_token",
        "token",
        "invitation_secret",
        "secret",
        "password",
        "memory_payload",
    }
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


_MIGRATION_0001 = """
CREATE TABLE IF NOT EXISTS models (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source_uri TEXT NOT NULL,
    revision TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL DEFAULT '',
    architecture TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    aimee_native_adapter_id TEXT,
    local_path TEXT NOT NULL DEFAULT '',
    sha256_manifest_json TEXT NOT NULL DEFAULT '{}',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    parent_model_id TEXT NOT NULL REFERENCES models(id) ON DELETE CASCADE,
    engine TEXT NOT NULL,
    cache_key TEXT NOT NULL UNIQUE,
    refcount INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'ready',
    disk_bytes INTEGER NOT NULL DEFAULT 0,
    path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deployments (
    id TEXT PRIMARY KEY,
    alias TEXT NOT NULL UNIQUE,
    model_id TEXT NOT NULL REFERENCES models(id) ON DELETE RESTRICT,
    artifact_id TEXT REFERENCES artifacts(id) ON DELETE SET NULL,
    engine TEXT NOT NULL,
    engine_version TEXT NOT NULL DEFAULT '',
    config_json TEXT NOT NULL DEFAULT '{}',
    device_pool_json TEXT NOT NULL DEFAULT '[]',
    priority INTEGER NOT NULL DEFAULT 50,
    startup_policy TEXT NOT NULL DEFAULT 'manual',
    wake_policy TEXT NOT NULL DEFAULT 'keep_stopped',
    desired_state TEXT NOT NULL DEFAULT 'stopped',
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deployment_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deployment_id TEXT NOT NULL REFERENCES deployments(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    config_json TEXT NOT NULL,
    rendered_spec_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'system',
    UNIQUE(deployment_id, revision)
);

CREATE TABLE IF NOT EXISTS deployment_runtime (
    deployment_id TEXT PRIMARY KEY REFERENCES deployments(id) ON DELETE CASCADE,
    systemd_unit TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    actual_vram_bytes INTEGER NOT NULL DEFAULT 0,
    actual_ram_bytes INTEGER NOT NULL DEFAULT 0,
    readiness TEXT NOT NULL DEFAULT 'stopped',
    health_checked_at TEXT,
    aimee_native_unit TEXT NOT NULL DEFAULT '',
    aimee_native_health TEXT NOT NULL DEFAULT 'disabled',
    last_error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS aimee_enrollment (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mode TEXT NOT NULL CHECK (mode IN ('local', 'remote')),
    endpoint_host TEXT NOT NULL DEFAULT '127.0.0.1',
    endpoint_port INTEGER NOT NULL DEFAULT 8743,
    profile_dir TEXT NOT NULL DEFAULT '/var/lib/smoothllm/aimee-client',
    status TEXT NOT NULL DEFAULT 'unenrolled',
    last_verified_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reservations (
    id TEXT PRIMARY KEY,
    deployment_id TEXT NOT NULL REFERENCES deployments(id) ON DELETE CASCADE,
    device_id TEXT NOT NULL,
    reserved_vram_bytes INTEGER NOT NULL DEFAULT 0,
    reserved_ram_bytes INTEGER NOT NULL DEFAULT 0,
    lease_state TEXT NOT NULL DEFAULT 'active',
    updated_at TEXT NOT NULL,
    UNIQUE(deployment_id, device_id)
);

CREATE TABLE IF NOT EXISTS operations (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    target_id TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    progress_current INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    progress_message TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    error_summary TEXT NOT NULL DEFAULT '',
    log_path TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    deployment_id TEXT NOT NULL REFERENCES deployments(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('manual', 'startup', 'on_demand', 'window')),
    spec_json TEXT NOT NULL DEFAULT '{}',
    timezone TEXT NOT NULL DEFAULT 'UTC',
    missed_event_policy TEXT NOT NULL DEFAULT 'skip',
    preemption_policy TEXT NOT NULL DEFAULT 'never_preempt',
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS capabilities_cache (
    cache_key TEXT PRIMARY KEY,
    engine TEXT NOT NULL,
    binary_sha256 TEXT NOT NULL DEFAULT '',
    plugin_manifest_hash TEXT NOT NULL DEFAULT '',
    runtime_tuple_hash TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL,
    qualification_tier TEXT NOT NULL,
    checked_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS benchmarks (
    id TEXT PRIMARY KEY,
    deployment_id TEXT,
    engine TEXT NOT NULL,
    model_id TEXT NOT NULL,
    hardware_arch TEXT NOT NULL DEFAULT '',
    profile TEXT NOT NULL DEFAULT '',
    aimee_native_enabled INTEGER NOT NULL DEFAULT 0,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    measured INTEGER NOT NULL DEFAULT 1,
    source_file TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    actor TEXT NOT NULL,
    source TEXT NOT NULL,
    action TEXT NOT NULL,
    target_id TEXT NOT NULL DEFAULT '',
    dry_run INTEGER NOT NULL DEFAULT 0,
    outcome TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS auth_users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'admin',
    must_change_password INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    session_id_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES auth_users(username) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_seen_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS api_tokens (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    token_hash TEXT NOT NULL UNIQUE,
    actor TEXT NOT NULL DEFAULT 'api',
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_operations_state ON operations(state);
CREATE INDEX IF NOT EXISTS idx_reservations_device_state ON reservations(device_id, lease_state);
CREATE INDEX IF NOT EXISTS idx_audit_events_timestamp ON audit_events(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_schedules_deployment ON schedules(deployment_id);
CREATE INDEX IF NOT EXISTS idx_benchmarks_engine_model ON benchmarks(engine, model_id);
"""

_MIGRATION_0002 = """
ALTER TABLE deployments ADD COLUMN mutex_group TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS package_snapshots (
    id TEXT PRIMARY KEY,
    engine TEXT NOT NULL,
    packages_json TEXT NOT NULL DEFAULT '[]',
    package_versions_json TEXT NOT NULL DEFAULT '{}',
    deployment_revisions_json TEXT NOT NULL DEFAULT '{}',
    artifact_ids_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_package_snapshots_engine ON package_snapshots(engine, created_at DESC);
"""

MIGRATIONS: tuple[tuple[int, str, str], ...] = (
    (1, "0001_initial_managed_inference_schema", _MIGRATION_0001),
    (2, "0002_package_snapshots_and_mutex_groups", _MIGRATION_0002),
)


class StateStore:
    """Thread-safe SQLite WAL state manager for SmoothLLM."""

    def __init__(self, db_path: Path = DEFAULT_STATE_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._conn_inode: int | None = None
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._apply_migrations()

    def _open_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-16000;")
        conn.execute("PRAGMA mmap_size=67108864;")
        return conn

    def _get_conn(self) -> sqlite3.Connection:
        cur_inode = self.db_path.stat().st_ino if self.db_path.exists() else None
        if self._conn is not None and cur_inode == self._conn_inode:
            return self._conn
        if self._conn is not None:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            self._conn = None
        self._conn = self._open_conn()
        self._conn_inode = self.db_path.stat().st_ino if self.db_path.exists() else None
        return self._conn

    def close(self) -> None:
        lock = getattr(self, "_lock", None)
        if lock is None:
            return
        with lock:
            conn = getattr(self, "_conn", None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                self._conn = None
                self._conn_inode = None

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._get_conn()
            try:
                yield conn
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                raise

    def _apply_migrations(self) -> None:
        with self._lock:
            existed_with_data = self.db_path.is_file() and self.db_path.stat().st_size > 0
            conn = self._open_conn()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY,
                        name TEXT NOT NULL,
                        applied_at TEXT NOT NULL
                    )
                    """
                )
                conn.commit()
                rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
                applied = {int(r["version"]) for r in rows}
                pending = [m for m in MIGRATIONS if m[0] not in applied]
                if not pending:
                    return
                if existed_with_data and applied:
                    max_ver = max(applied)
                    backup_path = self.db_path.with_name(
                        f"{self.db_path.name}.bak-v{max_ver}-{int(time.time())}"
                    )
                    shutil.copy2(self.db_path, backup_path)
                for version, name, sql in pending:
                    conn.executescript(sql)
                    conn.execute(
                        "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                        (version, name, utc_now_iso()),
                    )
                    conn.commit()
            finally:
                conn.close()

    def schema_version(self) -> int:
        with self._tx() as conn:
            row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()
            return int(row["v"]) if row and row["v"] is not None else 0

    def journal_mode(self) -> str:
        with self._tx() as conn:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""

    # ------------------------------------------------------------------
    # Startup reconciliation (ADR-0001 & ADR-0004)
    # ------------------------------------------------------------------

    def reconcile_on_startup(self, active_units: set[str] | None = None) -> dict[str, Any]:
        """Mark interrupted operations failed and release stale leases for non-active units."""
        now = utc_now_iso()
        active = active_units if active_units is not None else set()
        interrupted_ops: list[str] = []
        released_deployments: list[str] = []

        with self._tx() as conn:
            rows = conn.execute(
                "SELECT id FROM operations WHERE state IN ('running', 'cancelling')"
            ).fetchall()
            for row in rows:
                op_id = str(row["id"])
                interrupted_ops.append(op_id)
                conn.execute(
                    """
                    UPDATE operations
                    SET state = 'failed',
                        error_code = 'interrupted_by_restart',
                        error_summary = 'Operation interrupted by smoothllm-admin restart; retry safely.',
                        updated_at = ?,
                        finished_at = ?
                    WHERE id = ?
                    """,
                    (now, now, op_id),
                )

            rt_rows = conn.execute(
                "SELECT deployment_id, systemd_unit, readiness FROM deployment_runtime"
            ).fetchall()
            for rt in rt_rows:
                dep_id = str(rt["deployment_id"])
                unit = str(rt["systemd_unit"])
                if unit and unit not in active and rt["readiness"] not in ("stopped", "failed"):
                    released_deployments.append(dep_id)
                    conn.execute(
                        """
                        UPDATE deployment_runtime
                        SET readiness = 'stopped',
                            pid = NULL,
                            actual_vram_bytes = 0,
                            actual_ram_bytes = 0,
                            updated_at = ?
                        WHERE deployment_id = ?
                        """,
                        (now, dep_id),
                    )
                    conn.execute(
                        """
                        UPDATE reservations
                        SET lease_state = 'released', updated_at = ?
                        WHERE deployment_id = ? AND lease_state = 'active'
                        """,
                        (now, dep_id),
                    )

        return {
            "reconciled_at": now,
            "interrupted_operations": interrupted_ops,
            "released_deployments": released_deployments,
        }

    # ------------------------------------------------------------------
    # Models
    # ------------------------------------------------------------------

    def upsert_model(self, model: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        model_id = str(model.get("id") or f"mdl-{uuid.uuid4().hex[:12]}")
        name = str(model.get("name") or model_id)
        source_uri = str(model.get("source_uri") or "")
        revision = str(model.get("revision") or "")
        license_name = str(model.get("license") or "")
        architecture = str(model.get("architecture") or "")
        metadata = model.get("metadata") if isinstance(model.get("metadata"), dict) else {}
        aimee_adapter_id = model.get("aimee_native_adapter_id")
        if aimee_adapter_id is not None:
            aimee_adapter_id = str(aimee_adapter_id)
        local_path = str(model.get("local_path") or "")
        sha256_manifest = (
            model.get("sha256_manifest") if isinstance(model.get("sha256_manifest"), dict) else {}
        )
        size_bytes = int(model.get("size_bytes") or 0)

        with self._tx() as conn:
            existing = conn.execute("SELECT created_at FROM models WHERE id = ?", (model_id,)).fetchone()
            created_at = str(existing["created_at"]) if existing else now
            conn.execute(
                """
                INSERT INTO models (
                    id, name, source_uri, revision, license, architecture,
                    metadata_json, aimee_native_adapter_id, local_path,
                    sha256_manifest_json, size_bytes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    source_uri = excluded.source_uri,
                    revision = excluded.revision,
                    license = excluded.license,
                    architecture = excluded.architecture,
                    metadata_json = excluded.metadata_json,
                    aimee_native_adapter_id = excluded.aimee_native_adapter_id,
                    local_path = excluded.local_path,
                    sha256_manifest_json = excluded.sha256_manifest_json,
                    size_bytes = excluded.size_bytes,
                    updated_at = excluded.updated_at
                """,
                (
                    model_id,
                    name,
                    source_uri,
                    revision,
                    license_name,
                    architecture,
                    _json_dumps(metadata),
                    aimee_adapter_id,
                    local_path,
                    _json_dumps(sha256_manifest),
                    size_bytes,
                    created_at,
                    now,
                ),
            )
        return self.get_model(model_id)  # type: ignore[return-value]

    def _row_to_model(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "source_uri": str(row["source_uri"]),
            "revision": str(row["revision"]),
            "license": str(row["license"]),
            "architecture": str(row["architecture"]),
            "metadata": _json_loads(row["metadata_json"], {}),
            "aimee_native_adapter_id": row["aimee_native_adapter_id"],
            "local_path": str(row["local_path"]),
            "sha256_manifest": _json_loads(row["sha256_manifest_json"], {}),
            "size_bytes": int(row["size_bytes"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def get_model(self, model_id: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM models WHERE id = ?", (model_id,)).fetchone()
            return self._row_to_model(row) if row else None

    def list_models(self) -> list[dict[str, Any]]:
        with self._tx() as conn:
            rows = conn.execute("SELECT * FROM models ORDER BY created_at DESC, id ASC").fetchall()
            return [self._row_to_model(r) for r in rows]

    # ------------------------------------------------------------------
    # Deployments, revisions, runtime & reservations
    # ------------------------------------------------------------------

    @staticmethod
    def _sync_artifact_refcounts(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            UPDATE artifacts
            SET refcount = (
                SELECT COUNT(*) FROM deployments d WHERE d.artifact_id = artifacts.id
            )
            """
        )

    def save_deployment(
        self,
        *,
        deployment_id: str | None = None,
        alias: str,
        model_id: str,
        engine: str,
        config: dict[str, Any],
        device_pool: list[str],
        rendered_spec: dict[str, Any] | None = None,
        engine_version: str = "",
        artifact_id: str | None = None,
        priority: int = 50,
        startup_policy: str = "manual",
        wake_policy: str = "keep_stopped",
        desired_state: str = "validated",
        mutex_group: str | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        if desired_state not in VALID_DEPLOYMENT_STATES:
            raise ValueError(f"invalid desired_state {desired_state!r}")
        now = utc_now_iso()
        dep_id = deployment_id or f"dep-{uuid.uuid4().hex[:12]}"
        rendered = rendered_spec if isinstance(rendered_spec, dict) else {}
        resolved_mutex = (
            str(mutex_group).strip()
            if mutex_group is not None
            else str(config.get("mutex_group") or "").strip()
        )

        with self._tx() as conn:
            existing = conn.execute(
                "SELECT revision, created_at FROM deployments WHERE id = ?",
                (dep_id,),
            ).fetchone()
            if existing:
                next_rev = int(existing["revision"]) + 1
                created_at = str(existing["created_at"])
                conn.execute(
                    """
                    UPDATE deployments
                    SET alias = ?, model_id = ?, artifact_id = ?, engine = ?,
                        engine_version = ?, config_json = ?, device_pool_json = ?,
                        priority = ?, startup_policy = ?, wake_policy = ?,
                        desired_state = ?, mutex_group = ?, revision = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        alias,
                        model_id,
                        artifact_id,
                        engine,
                        engine_version,
                        _json_dumps(config),
                        _json_dumps(device_pool),
                        int(priority),
                        startup_policy,
                        wake_policy,
                        desired_state,
                        resolved_mutex,
                        next_rev,
                        now,
                        dep_id,
                    ),
                )
            else:
                next_rev = 1
                created_at = now
                conn.execute(
                    """
                    INSERT INTO deployments (
                        id, alias, model_id, artifact_id, engine, engine_version,
                        config_json, device_pool_json, priority, startup_policy,
                        wake_policy, desired_state, mutex_group, revision, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        dep_id,
                        alias,
                        model_id,
                        artifact_id,
                        engine,
                        engine_version,
                        _json_dumps(config),
                        _json_dumps(device_pool),
                        int(priority),
                        startup_policy,
                        wake_policy,
                        desired_state,
                        resolved_mutex,
                        next_rev,
                        created_at,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO deployment_runtime (
                        deployment_id, systemd_unit, readiness, aimee_native_unit,
                        aimee_native_health, updated_at
                    ) VALUES (?, ?, 'stopped', ?, ?, ?)
                    """,
                    (
                        dep_id,
                        f"smoothllm-deploy@{dep_id}.service",
                        f"smoothllm-aimee-native@{dep_id}.service"
                        if bool((config.get("aimee_native") or {}).get("enabled"))
                        else "",
                        "configured"
                        if bool((config.get("aimee_native") or {}).get("enabled"))
                        else "disabled",
                        now,
                    ),
                )

            conn.execute(
                """
                INSERT INTO deployment_revisions (
                    deployment_id, revision, config_json, rendered_spec_json, created_at, actor
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (dep_id, next_rev, _json_dumps(config), _json_dumps(rendered), now, actor),
            )
            self._sync_artifact_refcounts(conn)
        return self.get_deployment(dep_id)  # type: ignore[return-value]

    def rollback_deployment(
        self,
        deployment_id: str,
        target_revision: int | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        """Create a new revision restoring a previous immutable config snapshot."""
        now = utc_now_iso()
        with self._tx() as conn:
            dep = conn.execute(
                "SELECT * FROM deployments WHERE id = ?", (deployment_id,)
            ).fetchone()
            if not dep:
                raise KeyError(f"deployment '{deployment_id}' not found")
            current_rev = int(dep["revision"])
            rev_to_load = target_revision if target_revision is not None else current_rev - 1
            if rev_to_load < 1:
                raise ValueError("no earlier revision available for rollback")
            snap = conn.execute(
                """
                SELECT * FROM deployment_revisions
                WHERE deployment_id = ? AND revision = ?
                """,
                (deployment_id, rev_to_load),
            ).fetchone()
            if not snap:
                raise ValueError(f"revision {rev_to_load} not found for deployment '{deployment_id}'")
            next_rev = current_rev + 1
            conn.execute(
                """
                UPDATE deployments
                SET config_json = ?, revision = ?, updated_at = ?
                WHERE id = ?
                """,
                (snap["config_json"], next_rev, now, deployment_id),
            )
            conn.execute(
                """
                INSERT INTO deployment_revisions (
                    deployment_id, revision, config_json, rendered_spec_json, created_at, actor
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    deployment_id,
                    next_rev,
                    snap["config_json"],
                    snap["rendered_spec_json"],
                    now,
                    actor,
                ),
            )
        return self.get_deployment(deployment_id)  # type: ignore[return-value]

    def _row_to_deployment(self, row: sqlite3.Row, runtime: sqlite3.Row | None) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "alias": str(row["alias"]),
            "model_id": str(row["model_id"]),
            "artifact_id": row["artifact_id"],
            "engine": str(row["engine"]),
            "engine_version": str(row["engine_version"]),
            "config": _json_loads(row["config_json"], {}),
            "device_pool": _json_loads(row["device_pool_json"], []),
            "priority": int(row["priority"]),
            "startup_policy": str(row["startup_policy"]),
            "wake_policy": str(row["wake_policy"]),
            "desired_state": str(row["desired_state"]),
            "mutex_group": str(row["mutex_group"]) if "mutex_group" in row.keys() else "",
            "revision": int(row["revision"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "runtime": (
                {
                    "systemd_unit": str(runtime["systemd_unit"]),
                    "pid": runtime["pid"],
                    "actual_vram_bytes": int(runtime["actual_vram_bytes"]),
                    "actual_ram_bytes": int(runtime["actual_ram_bytes"]),
                    "readiness": str(runtime["readiness"]),
                    "health_checked_at": runtime["health_checked_at"],
                    "aimee_native_unit": str(runtime["aimee_native_unit"]),
                    "aimee_native_health": str(runtime["aimee_native_health"]),
                    "last_error": str(runtime["last_error"]),
                    "updated_at": str(runtime["updated_at"]),
                }
                if runtime
                else None
            ),
        }

    def get_deployment(self, deployment_id: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM deployments WHERE id = ?", (deployment_id,)
            ).fetchone()
            if not row:
                return None
            rt = conn.execute(
                "SELECT * FROM deployment_runtime WHERE deployment_id = ?", (deployment_id,)
            ).fetchone()
            revs = conn.execute(
                """
                SELECT revision, created_at, actor FROM deployment_revisions
                WHERE deployment_id = ? ORDER BY revision DESC
                """,
                (deployment_id,),
            ).fetchall()
            out = self._row_to_deployment(row, rt)
            out["revisions"] = [
                {
                    "revision": int(r["revision"]),
                    "created_at": str(r["created_at"]),
                    "actor": str(r["actor"]),
                }
                for r in revs
            ]
            return out

    def list_deployments(self) -> list[dict[str, Any]]:
        with self._tx() as conn:
            rows = conn.execute("SELECT * FROM deployments ORDER BY priority DESC, id ASC").fetchall()
            rt_map = {
                str(r["deployment_id"]): r
                for r in conn.execute("SELECT * FROM deployment_runtime").fetchall()
            }
            return [self._row_to_deployment(r, rt_map.get(str(r["id"]))) for r in rows]

    def set_reservations(
        self,
        deployment_id: str,
        per_device: dict[str, tuple[int, int]],
        lease_state: str = "active",
    ) -> None:
        """Persist per-device (vram_bytes, ram_bytes) reservations for a deployment."""
        now = utc_now_iso()
        with self._tx() as conn:
            conn.execute("DELETE FROM reservations WHERE deployment_id = ?", (deployment_id,))
            for device_id, (vram_bytes, ram_bytes) in per_device.items():
                conn.execute(
                    """
                    INSERT INTO reservations (
                        id, deployment_id, device_id, reserved_vram_bytes,
                        reserved_ram_bytes, lease_state, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"res-{uuid.uuid4().hex[:12]}",
                        deployment_id,
                        device_id,
                        int(vram_bytes),
                        int(ram_bytes),
                        lease_state,
                        now,
                    ),
                )

    def list_active_reservations(self, exclude_deployment_id: str | None = None) -> list[dict[str, Any]]:
        with self._tx() as conn:
            if exclude_deployment_id:
                rows = conn.execute(
                    """
                    SELECT r.*, d.alias, d.priority
                    FROM reservations r
                    JOIN deployments d ON d.id = r.deployment_id
                    WHERE r.lease_state = 'active' AND r.deployment_id != ?
                    """,
                    (exclude_deployment_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT r.*, d.alias, d.priority
                    FROM reservations r
                    JOIN deployments d ON d.id = r.deployment_id
                    WHERE r.lease_state = 'active'
                    """
                ).fetchall()
            return [
                {
                    "id": str(r["id"]),
                    "deployment_id": str(r["deployment_id"]),
                    "deployment_alias": str(r["alias"]),
                    "priority": int(r["priority"]),
                    "device_id": str(r["device_id"]),
                    "reserved_vram_bytes": int(r["reserved_vram_bytes"]),
                    "reserved_ram_bytes": int(r["reserved_ram_bytes"]),
                    "lease_state": str(r["lease_state"]),
                    "updated_at": str(r["updated_at"]),
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Aimee enrollment metadata (zero-secret boundary per ADR-0001/0007)
    # ------------------------------------------------------------------

    def set_aimee_enrollment(self, metadata: dict[str, Any]) -> dict[str, Any]:
        forbidden = _FORBIDDEN_ENROLLMENT_SECRET_KEYS.intersection(
            {str(k).lower() for k in metadata.keys()}
        )
        if forbidden:
            raise ValueError(
                f"aimee_enrollment refuses secret fields {sorted(forbidden)}; "
                "mTLS credentials must remain strictly in owner-only 0600 files"
            )
        mode = str(metadata.get("mode") or "local")
        if mode not in ("local", "remote"):
            raise ValueError("aimee_enrollment mode must be 'local' or 'remote'")
        endpoint_host = str(metadata.get("endpoint_host") or "127.0.0.1").strip()
        if not endpoint_host:
            raise ValueError("endpoint_host must be non-empty")
        endpoint_port = int(metadata.get("endpoint_port") or 8743)
        if endpoint_port < 1 or endpoint_port > 65535:
            raise ValueError("endpoint_port must be between 1 and 65535")
        profile_dir = str(metadata.get("profile_dir") or "/var/lib/smoothllm/aimee-client").strip()
        status = str(metadata.get("status") or "unenrolled").strip()
        last_verified_at = metadata.get("last_verified_at")
        now = utc_now_iso()

        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO aimee_enrollment (
                    id, mode, endpoint_host, endpoint_port, profile_dir,
                    status, last_verified_at, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    mode = excluded.mode,
                    endpoint_host = excluded.endpoint_host,
                    endpoint_port = excluded.endpoint_port,
                    profile_dir = excluded.profile_dir,
                    status = excluded.status,
                    last_verified_at = excluded.last_verified_at,
                    updated_at = excluded.updated_at
                """,
                (mode, endpoint_host, endpoint_port, profile_dir, status, last_verified_at, now),
            )
        return self.get_aimee_enrollment()

    def get_aimee_enrollment(self) -> dict[str, Any]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM aimee_enrollment WHERE id = 1").fetchone()
            if not row:
                return {
                    "mode": "local",
                    "endpoint_host": "127.0.0.1",
                    "endpoint_port": 8743,
                    "profile_dir": "/var/lib/smoothllm/aimee-client",
                    "status": "unenrolled",
                    "last_verified_at": None,
                    "updated_at": None,
                }
            return {
                "mode": str(row["mode"]),
                "endpoint_host": str(row["endpoint_host"]),
                "endpoint_port": int(row["endpoint_port"]),
                "profile_dir": str(row["profile_dir"]),
                "status": str(row["status"]),
                "last_verified_at": row["last_verified_at"],
                "updated_at": str(row["updated_at"]),
            }

    # ------------------------------------------------------------------
    # Operations
    # ------------------------------------------------------------------

    def create_operation(
        self,
        *,
        kind: str,
        target_id: str = "",
        state: str = "queued",
        progress_total: int = 0,
        progress_message: str = "",
        log_path: str = "",
    ) -> dict[str, Any]:
        if state not in VALID_OPERATION_STATES:
            raise ValueError(f"invalid operation state {state!r}")
        now = utc_now_iso()
        op_id = f"op-{uuid.uuid4().hex[:12]}"
        finished_at = now if state in ("succeeded", "failed", "cancelled") else None
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO operations (
                    id, kind, target_id, state, progress_current, progress_total,
                    progress_message, log_path, started_at, updated_at, finished_at
                ) VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    op_id,
                    kind,
                    target_id,
                    state,
                    int(progress_total),
                    progress_message,
                    log_path,
                    now,
                    now,
                    finished_at,
                ),
            )
        return self.get_operation(op_id)  # type: ignore[return-value]

    def update_operation(
        self,
        op_id: str,
        *,
        state: str | None = None,
        progress_current: int | None = None,
        progress_total: int | None = None,
        progress_message: str | None = None,
        error_code: str | None = None,
        error_summary: str | None = None,
        log_path: str | None = None,
    ) -> dict[str, Any] | None:
        if state is not None and state not in VALID_OPERATION_STATES:
            raise ValueError(f"invalid operation state {state!r}")
        now = utc_now_iso()
        sets = ["updated_at = ?"]
        params: list[Any] = [now]
        if state is not None:
            sets.append("state = ?")
            params.append(state)
            if state in ("succeeded", "failed", "cancelled"):
                sets.append("finished_at = ?")
                params.append(now)
        if progress_current is not None:
            sets.append("progress_current = ?")
            params.append(int(progress_current))
        if progress_total is not None:
            sets.append("progress_total = ?")
            params.append(int(progress_total))
        if progress_message is not None:
            sets.append("progress_message = ?")
            params.append(progress_message)
        if error_code is not None:
            sets.append("error_code = ?")
            params.append(error_code)
        if error_summary is not None:
            sets.append("error_summary = ?")
            params.append(error_summary)
        if log_path is not None:
            sets.append("log_path = ?")
            params.append(log_path)
        params.append(op_id)

        with self._tx() as conn:
            conn.execute(f"UPDATE operations SET {', '.join(sets)} WHERE id = ?", params)
        return self.get_operation(op_id)

    def _row_to_operation(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "kind": str(row["kind"]),
            "target_id": str(row["target_id"]),
            "state": str(row["state"]),
            "progress_current": int(row["progress_current"]),
            "progress_total": int(row["progress_total"]),
            "progress_message": str(row["progress_message"]),
            "error_code": str(row["error_code"]),
            "error_summary": str(row["error_summary"]),
            "log_path": str(row["log_path"]),
            "started_at": str(row["started_at"]),
            "updated_at": str(row["updated_at"]),
            "finished_at": row["finished_at"],
        }

    def get_operation(self, op_id: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM operations WHERE id = ?", (op_id,)).fetchone()
            return self._row_to_operation(row) if row else None

    def list_operations(self, *, active_only: bool = False, limit: int = 100) -> list[dict[str, Any]]:
        with self._tx() as conn:
            if active_only:
                rows = conn.execute(
                    """
                    SELECT * FROM operations
                    WHERE state IN ('queued', 'running', 'cancelling')
                    ORDER BY started_at DESC LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM operations ORDER BY started_at DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [self._row_to_operation(r) for r in rows]

    # ------------------------------------------------------------------
    # Capabilities cache
    # ------------------------------------------------------------------

    def put_capabilities_cache(
        self,
        *,
        cache_key: str,
        engine: str,
        binary_sha256: str,
        plugin_manifest_hash: str,
        runtime_tuple_hash: str,
        capabilities: dict[str, Any],
        qualification_tier: str,
    ) -> None:
        now = utc_now_iso()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO capabilities_cache (
                    cache_key, engine, binary_sha256, plugin_manifest_hash,
                    runtime_tuple_hash, capabilities_json, qualification_tier, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    capabilities_json = excluded.capabilities_json,
                    qualification_tier = excluded.qualification_tier,
                    checked_at = excluded.checked_at
                """,
                (
                    cache_key,
                    engine,
                    binary_sha256,
                    plugin_manifest_hash,
                    runtime_tuple_hash,
                    _json_dumps(capabilities),
                    qualification_tier,
                    now,
                ),
            )

    def get_capabilities_cache(self, cache_key: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM capabilities_cache WHERE cache_key = ?", (cache_key,)
            ).fetchone()
            if not row:
                return None
            return {
                "cache_key": str(row["cache_key"]),
                "engine": str(row["engine"]),
                "binary_sha256": str(row["binary_sha256"]),
                "plugin_manifest_hash": str(row["plugin_manifest_hash"]),
                "runtime_tuple_hash": str(row["runtime_tuple_hash"]),
                "capabilities": _json_loads(row["capabilities_json"], {}),
                "qualification_tier": str(row["qualification_tier"]),
                "checked_at": str(row["checked_at"]),
            }

    # ------------------------------------------------------------------
    # Append-only audit events
    # ------------------------------------------------------------------

    def record_audit_event(
        self,
        *,
        actor: str,
        source: str,
        action: str,
        target_id: str = "",
        dry_run: bool = False,
        outcome: str = "ok",
        detail: dict[str, Any] | None = None,
    ) -> int:
        with self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO audit_events (
                    timestamp, actor, source, action, target_id, dry_run, outcome, detail_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utc_now_iso(),
                    actor,
                    source,
                    action,
                    target_id,
                    1 if dry_run else 0,
                    outcome,
                    _json_dumps(detail or {}),
                ),
            )
            return int(cur.lastrowid or 0)

    def list_audit_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._tx() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()
            return [
                {
                    "id": int(r["id"]),
                    "timestamp": str(r["timestamp"]),
                    "actor": str(r["actor"]),
                    "source": str(r["source"]),
                    "action": str(r["action"]),
                    "target_id": str(r["target_id"]),
                    "dry_run": bool(r["dry_run"]),
                    "outcome": str(r["outcome"]),
                    "detail": _json_loads(r["detail_json"], {}),
                }
                for r in rows
            ]

    def delete_model(self, model_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM models WHERE id = ?", (model_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Artifacts
    # ------------------------------------------------------------------

    def upsert_artifact(self, artifact: dict[str, Any]) -> dict[str, Any]:
        now = utc_now_iso()
        art_id = str(artifact.get("id") or f"art-{uuid.uuid4().hex[:12]}")
        parent_model_id = str(artifact["parent_model_id"])
        engine = str(artifact["engine"])
        cache_key = str(artifact["cache_key"])
        refcount = int(artifact.get("refcount", 0))
        state = str(artifact.get("state") or "ready")
        disk_bytes = int(artifact.get("disk_bytes") or 0)
        path = str(artifact.get("path") or "")

        with self._tx() as conn:
            existing = conn.execute(
                "SELECT id, created_at FROM artifacts WHERE cache_key = ?", (cache_key,)
            ).fetchone()
            if existing:
                art_id = str(existing["id"])
                created_at = str(existing["created_at"])
                conn.execute(
                    """
                    UPDATE artifacts
                    SET parent_model_id = ?, engine = ?, refcount = ?, state = ?,
                        disk_bytes = ?, path = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (parent_model_id, engine, refcount, state, disk_bytes, path, now, art_id),
                )
            else:
                created_at = now
                conn.execute(
                    """
                    INSERT INTO artifacts (
                        id, parent_model_id, engine, cache_key, refcount, state,
                        disk_bytes, path, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        art_id,
                        parent_model_id,
                        engine,
                        cache_key,
                        refcount,
                        state,
                        disk_bytes,
                        path,
                        created_at,
                        now,
                    ),
                )
        return self.get_artifact(art_id)  # type: ignore[return-value]

    def _row_to_artifact(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "parent_model_id": str(row["parent_model_id"]),
            "engine": str(row["engine"]),
            "cache_key": str(row["cache_key"]),
            "refcount": int(row["refcount"]),
            "state": str(row["state"]),
            "disk_bytes": int(row["disk_bytes"]),
            "path": str(row["path"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
            return self._row_to_artifact(row) if row else None

    def get_artifact_by_cache_key(self, cache_key: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM artifacts WHERE cache_key = ?", (cache_key,)
            ).fetchone()
            return self._row_to_artifact(row) if row else None

    def list_artifacts(self, *, parent_model_id: str | None = None) -> list[dict[str, Any]]:
        with self._tx() as conn:
            if parent_model_id:
                rows = conn.execute(
                    "SELECT * FROM artifacts WHERE parent_model_id = ? ORDER BY created_at DESC",
                    (parent_model_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM artifacts ORDER BY created_at DESC, id ASC"
                ).fetchall()
            return [self._row_to_artifact(r) for r in rows]

    def delete_artifact(self, artifact_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM artifacts WHERE id = ?", (artifact_id,))
            return cur.rowcount > 0

    def get_deployment_by_alias(self, alias: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute("SELECT id FROM deployments WHERE alias = ?", (alias,)).fetchone()
            if not row:
                return None
            return self.get_deployment(str(row["id"]))

    def update_deployment_state(self, deployment_id: str, desired_state: str) -> dict[str, Any] | None:
        if desired_state not in VALID_DEPLOYMENT_STATES:
            raise ValueError(f"invalid desired_state {desired_state!r}")
        now = utc_now_iso()
        with self._tx() as conn:
            conn.execute(
                "UPDATE deployments SET desired_state = ?, updated_at = ? WHERE id = ?",
                (desired_state, now, deployment_id),
            )
        return self.get_deployment(deployment_id)

    def update_deployment_runtime(
        self,
        deployment_id: str,
        *,
        readiness: str | None = None,
        pid: int | None = None,
        actual_vram_bytes: int | None = None,
        actual_ram_bytes: int | None = None,
        systemd_unit: str | None = None,
        aimee_native_unit: str | None = None,
        aimee_native_health: str | None = None,
        health_checked_at: str | None = None,
        last_error: str | None = None,
        clear_pid: bool = False,
    ) -> dict[str, Any] | None:
        now = utc_now_iso()
        checked_ts = health_checked_at or now
        with self._tx() as conn:
            existing = conn.execute(
                "SELECT * FROM deployment_runtime WHERE deployment_id = ?", (deployment_id,)
            ).fetchone()
            if not existing:
                conn.execute(
                    """
                    INSERT INTO deployment_runtime (
                        deployment_id, systemd_unit, pid, actual_vram_bytes, actual_ram_bytes,
                        readiness, health_checked_at, aimee_native_unit, aimee_native_health,
                        last_error, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        deployment_id,
                        systemd_unit or f"smoothllm-deploy@{deployment_id}.service",
                        None if clear_pid else pid,
                        int(actual_vram_bytes or 0),
                        int(actual_ram_bytes or 0),
                        readiness or "stopped",
                        checked_ts,
                        aimee_native_unit or "",
                        aimee_native_health or "disabled",
                        last_error or "",
                        now,
                    ),
                )
            else:
                sets = ["updated_at = ?", "health_checked_at = ?"]
                params: list[Any] = [now, checked_ts]
                if readiness is not None:
                    sets.append("readiness = ?")
                    params.append(readiness)
                if clear_pid:
                    sets.append("pid = NULL")
                elif pid is not None:
                    sets.append("pid = ?")
                    params.append(int(pid))
                if actual_vram_bytes is not None:
                    sets.append("actual_vram_bytes = ?")
                    params.append(int(actual_vram_bytes))
                if actual_ram_bytes is not None:
                    sets.append("actual_ram_bytes = ?")
                    params.append(int(actual_ram_bytes))
                if systemd_unit is not None:
                    sets.append("systemd_unit = ?")
                    params.append(systemd_unit)
                if aimee_native_unit is not None:
                    sets.append("aimee_native_unit = ?")
                    params.append(aimee_native_unit)
                if aimee_native_health is not None:
                    sets.append("aimee_native_health = ?")
                    params.append(aimee_native_health)
                if last_error is not None:
                    sets.append("last_error = ?")
                    params.append(last_error)
                params.append(deployment_id)
                conn.execute(
                    f"UPDATE deployment_runtime SET {', '.join(sets)} WHERE deployment_id = ?",
                    params,
                )
        return self.get_deployment(deployment_id)

    def delete_deployment(self, deployment_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM deployments WHERE id = ?", (deployment_id,))
            if cur.rowcount > 0:
                self._sync_artifact_refcounts(conn)
            return cur.rowcount > 0

    def release_reservations(self, deployment_id: str) -> int:
        now = utc_now_iso()
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE reservations SET lease_state = 'released', updated_at = ? "
                "WHERE deployment_id = ? AND lease_state = 'active'",
                (now, deployment_id),
            )
            return cur.rowcount

    # ------------------------------------------------------------------
    # Schedules
    # ------------------------------------------------------------------

    def save_schedule(
        self,
        *,
        schedule_id: str | None = None,
        deployment_id: str,
        kind: str,
        spec: dict[str, Any] | None = None,
        timezone_name: str = "UTC",
        missed_event_policy: str = "skip",
        preemption_policy: str = "never_preempt",
        enabled: bool = True,
    ) -> dict[str, Any]:
        if kind not in ("manual", "startup", "on_demand", "window"):
            raise ValueError(f"invalid schedule kind {kind!r}")
        if missed_event_policy not in ("skip", "run_once_if_within_window"):
            raise ValueError(f"invalid missed_event_policy {missed_event_policy!r}")
        if preemption_policy not in ("never_preempt", "drain_lower_priority"):
            raise ValueError(f"invalid preemption_policy {preemption_policy!r}")
        sched_id = schedule_id or f"sch-{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO schedules (
                    id, deployment_id, kind, spec_json, timezone,
                    missed_event_policy, preemption_policy, enabled, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    deployment_id = excluded.deployment_id,
                    kind = excluded.kind,
                    spec_json = excluded.spec_json,
                    timezone = excluded.timezone,
                    missed_event_policy = excluded.missed_event_policy,
                    preemption_policy = excluded.preemption_policy,
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (
                    sched_id,
                    deployment_id,
                    kind,
                    _json_dumps(spec or {}),
                    timezone_name,
                    missed_event_policy,
                    preemption_policy,
                    1 if enabled else 0,
                    now,
                ),
            )
        return self.get_schedule(sched_id)  # type: ignore[return-value]

    def _row_to_schedule(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "deployment_id": str(row["deployment_id"]),
            "kind": str(row["kind"]),
            "spec": _json_loads(row["spec_json"], {}),
            "timezone": str(row["timezone"]),
            "missed_event_policy": str(row["missed_event_policy"]),
            "preemption_policy": str(row["preemption_policy"]),
            "enabled": bool(row["enabled"]),
            "updated_at": str(row["updated_at"]),
        }

    def get_schedule(self, schedule_id: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
            return self._row_to_schedule(row) if row else None

    def list_schedules(self, *, deployment_id: str | None = None) -> list[dict[str, Any]]:
        with self._tx() as conn:
            if deployment_id:
                rows = conn.execute(
                    "SELECT * FROM schedules WHERE deployment_id = ? ORDER BY id ASC",
                    (deployment_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM schedules ORDER BY id ASC").fetchall()
            return [self._row_to_schedule(r) for r in rows]

    def delete_schedule(self, schedule_id: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Benchmarks
    # ------------------------------------------------------------------

    def record_benchmark(
        self,
        *,
        engine: str,
        model_id: str,
        metrics: dict[str, Any],
        deployment_id: str | None = None,
        hardware_arch: str = "",
        profile: str = "",
        aimee_native_enabled: bool = False,
        measured: bool = True,
        source_file: str = "",
        benchmark_id: str | None = None,
    ) -> dict[str, Any]:
        bench_id = benchmark_id or f"bmk-{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO benchmarks (
                    id, deployment_id, engine, model_id, hardware_arch, profile,
                    aimee_native_enabled, metrics_json, measured, source_file, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bench_id,
                    deployment_id,
                    engine,
                    model_id,
                    hardware_arch,
                    profile,
                    1 if aimee_native_enabled else 0,
                    _json_dumps(metrics),
                    1 if measured else 0,
                    source_file,
                    now,
                ),
            )
        return self.get_benchmark(bench_id)  # type: ignore[return-value]

    def _row_to_benchmark(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "deployment_id": row["deployment_id"],
            "engine": str(row["engine"]),
            "model_id": str(row["model_id"]),
            "hardware_arch": str(row["hardware_arch"]),
            "profile": str(row["profile"]),
            "aimee_native_enabled": bool(row["aimee_native_enabled"]),
            "metrics": _json_loads(row["metrics_json"], {}),
            "measured": bool(row["measured"]),
            "source_file": str(row["source_file"]),
            "created_at": str(row["created_at"]),
        }

    def get_benchmark(self, benchmark_id: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM benchmarks WHERE id = ?", (benchmark_id,)).fetchone()
            return self._row_to_benchmark(row) if row else None

    def list_benchmarks(
        self,
        *,
        engine: str | None = None,
        model_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if engine:
            clauses.append("engine = ?")
            params.append(engine)
        if model_id:
            clauses.append("model_id = ?")
            params.append(model_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limit))
        with self._tx() as conn:
            rows = conn.execute(
                f"SELECT * FROM benchmarks {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._row_to_benchmark(r) for r in rows]

    def invalidate_capabilities_cache(self, engine: str | None = None) -> int:
        with self._tx() as conn:
            if engine:
                cur = conn.execute("DELETE FROM capabilities_cache WHERE engine = ?", (engine,))
            else:
                cur = conn.execute("DELETE FROM capabilities_cache")
            return cur.rowcount

    def clone_deployment(
        self,
        source_deployment_id: str,
        *,
        new_alias: str,
        listen_port: int | None = None,
        actor: str = "system",
    ) -> dict[str, Any]:
        """Clone an existing deployment into a new stopped/validated deployment with its own alias."""
        src = self.get_deployment(source_deployment_id)
        if not src:
            raise KeyError(f"deployment {source_deployment_id!r} not found")
        clean_alias = new_alias.strip()
        if not clean_alias:
            raise ValueError("new_alias must be non-empty")
        cfg = dict(src.get("config") or {})
        if listen_port is not None:
            cfg["listen_port"] = int(listen_port)
        elif "listen_port" in cfg:
            cfg["listen_port"] = int(cfg["listen_port"]) + 1
        return self.save_deployment(
            alias=clean_alias,
            model_id=str(src["model_id"]),
            engine=str(src["engine"]),
            config=cfg,
            device_pool=list(src.get("device_pool") or []),
            engine_version=str(src.get("engine_version") or ""),
            artifact_id=src.get("artifact_id"),
            priority=int(src.get("priority", 50)),
            startup_policy=str(src.get("startup_policy") or "manual"),
            wake_policy=str(src.get("wake_policy") or "keep_stopped"),
            desired_state="validated",
            mutex_group=str(src.get("mutex_group") or ""),
            actor=actor,
        )

    # ------------------------------------------------------------------
    # Package & config pre-upgrade snapshots (ADR-0003 §3 reversibility)
    # ------------------------------------------------------------------

    def create_package_snapshot(
        self,
        *,
        engine: str,
        packages: list[str],
        package_versions: dict[str, str],
        deployment_revisions: dict[str, int] | None = None,
        artifact_ids: list[str] | None = None,
        notes: str = "",
        actor: str = "system",
    ) -> dict[str, Any]:
        snap_id = f"psnap-{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO package_snapshots (
                    id, engine, packages_json, package_versions_json,
                    deployment_revisions_json, artifact_ids_json, notes, actor, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snap_id,
                    engine,
                    _json_dumps(list(packages)),
                    _json_dumps(dict(package_versions)),
                    _json_dumps(dict(deployment_revisions or {})),
                    _json_dumps(list(artifact_ids or [])),
                    notes,
                    actor,
                    now,
                ),
            )
        return self.get_package_snapshot(snap_id)  # type: ignore[return-value]

    def _row_to_package_snapshot(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "engine": str(row["engine"]),
            "packages": _json_loads(row["packages_json"], []),
            "package_versions": _json_loads(row["package_versions_json"], {}),
            "deployment_revisions": _json_loads(row["deployment_revisions_json"], {}),
            "artifact_ids": _json_loads(row["artifact_ids_json"], []),
            "notes": str(row["notes"]),
            "actor": str(row["actor"]),
            "created_at": str(row["created_at"]),
        }

    def get_package_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT * FROM package_snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
            return self._row_to_package_snapshot(row) if row else None

    def list_package_snapshots(
        self,
        *,
        engine: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        with self._tx() as conn:
            if engine:
                rows = conn.execute(
                    "SELECT * FROM package_snapshots WHERE engine = ? ORDER BY created_at DESC LIMIT ?",
                    (engine, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM package_snapshots ORDER BY created_at DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [self._row_to_package_snapshot(r) for r in rows]
