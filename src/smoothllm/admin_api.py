"""Local-only HTTP administration and managed inference control plane for SmoothLLM.

Preserves all Milestone 0.2-0.4 diagnostics, profile, tuple, network, power, and Radiance routes
while extending in-place per ADR-0001..0007 with:
- Durable SQLite WAL state (models, artifacts, deployments, revisions, reservations, operations,
  schedules, capabilities cache, benchmarks, audit log, zero-secret Aimee enrollment)
- Dual auth (HttpOnly/SameSite=Strict cookie sessions + CSRF + revocable Bearer API tokens +
  legacy static --auth-token)
- Versioned EngineAdapters (llama.cpp, Radiance, Strata) and first-class Aimee / aimee-native
- Cooperative per-device admission, scheduling, sleep inhibition, and SSE event streaming
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from smoothllm import __version__
from smoothllm.adapters import (
    DeploymentIntent,
    EngineRegistry,
    HostDevice,
    HostInventory,
    ModelRecord,
    build_host_inventory_from_snapshot,
    create_default_registry,
    detect_legacy_radiance_setup,
)
from smoothllm.aimee import (
    DEFAULT_AIMEE_CLI_BIN,
    DEFAULT_AIMEE_NATIVE_BIN,
    SUPPORTED_AIMEE_MODELS,
    default_aimee_native_port,
    inspect_aimee_status,
)
from smoothllm.apt_check import inspect_apt_config
from smoothllm.auth import (
    CSRF_HEADER_NAME,
    DEFAULT_SESSION_IDLE_SECONDS,
    AuthManager,
    AuthPrincipal,
    build_session_cookie_header,
    parse_session_cookie,
)
from smoothllm.engine_recommend import recommend_engine_for_model
from smoothllm.gate import evaluate_qualification_gate
from smoothllm.heterogeneous_amd import evaluate_mi50_expansion_gate, plan_heterogeneous_amd
from smoothllm.hostctl import DEFAULT_HOSTCTL_SOCKET, HostCtlClient, validate_apt_package, validate_apt_package_spec
from smoothllm.inventory import discover_inventory
from smoothllm.manifest import build_runtime_manifest
from smoothllm.managed_bench import execute_managed_benchmark_operation, load_managed_suite_profile
from smoothllm.models import DEFAULT_ARTIFACTS_ROOT, DEFAULT_MODELS_ROOT, ModelLibrary, discover_hf_models
from smoothllm.network import DEFAULT_NETWORKD_DIR, configure_interface, inspect_network
from smoothllm.gpu_power import (
    apply_gpu_power_caps,
    probe_gpu_power_caps,
    restore_gpu_power_caps,
)
from smoothllm.power import (
    AMD_DPM_POLICIES,
    DEFAULT_POWER_CONFIG_PATH,
    PowerConfig,
    apply_amd_dpm_policy,
    enable_wol,
    evaluate_sleep_eligibility,
    inspect_sleep_daemon,
    probe_power_status,
    read_amd_dpm_state,
    restore_amd_dpm_state,
    save_power_config,
    set_sleep_daemon,
)
from smoothllm.profiles import DEFAULT_PROFILE_DIRS, get_active_profile, list_profiles, select_profile
from smoothllm.radiance import (
    DEFAULT_RADIANCE_BINARY,
    DEFAULT_RADIANCE_CONFIG_PATH,
    configure_radiance,
    control_radiance_service,
    inspect_radiance,
    parse_radiance_yaml_all_models,
    snapshot_radiance_config,
)
from smoothllm.smoothinfer import (
    AIMEE_NATIVE_SMOOTHINFER_UNIT,
    DEFAULT_SMOOTHINFER_BACKENDS_DIR,
    DEFAULT_SMOOTHINFER_BIN,
    DEFAULT_SMOOTHINFER_CONFIG_PATH,
    DEFAULT_SMOOTHINFER_ENV_PATH,
    SMOOTHINFER_SERVICE_UNIT,
    configure_smoothinfer,
    control_smoothinfer_service,
    inspect_smoothinfer,
    probe_smoothinfer_devices,
)
from smoothllm.recommend import recommend_tuples
from smoothllm.rollback import (
    DEFAULT_SNAPSHOT_DIR,
    build_rollback_plan,
    inspect_rollback_status,
    load_last_known_good,
)
from smoothllm.scheduler import (
    DeploymentScheduler,
    compute_sleep_inhibition,
    evaluate_schedule_window,
)
from smoothllm.state import StateStore, utc_now_iso
from smoothllm.system import collect_sleep_eligibility_report, collect_system_report
from smoothllm.topology import probe_topology
from smoothllm.tuples import load_tuple, verify_system_against_tuple

_SECRET_REDACT_RE = re.compile(
    r"(?i)(authorization:\s*bearer\s+\S+|hf_[A-Za-z0-9]{8,}|smllm_[A-Za-z0-9_-]{8,})"
)


@dataclass
class AdminConfig:
    host: str = "127.0.0.1"
    port: int = 8420
    tuples_dir: Path = Path("/usr/share/smoothllm/tuples")
    benchmarks_dir: Path = Path("/var/lib/smoothllm/benchmarks")
    snapshots_dir: Path = DEFAULT_SNAPSHOT_DIR
    profile_dirs: tuple[Path, ...] = DEFAULT_PROFILE_DIRS
    ui_dir: Path | None = None
    auth_token: str | None = None
    allow_mutations: bool = False
    power_config_path: Path = DEFAULT_POWER_CONFIG_PATH
    networkd_dir: Path = DEFAULT_NETWORKD_DIR
    radiance_config_path: Path = DEFAULT_RADIANCE_CONFIG_PATH
    radiance_binary_path: Path = DEFAULT_RADIANCE_BINARY
    smoothinfer_config_path: Path = DEFAULT_SMOOTHINFER_CONFIG_PATH
    smoothinfer_env_path: Path = DEFAULT_SMOOTHINFER_ENV_PATH
    smoothinfer_binary_path: Path = DEFAULT_SMOOTHINFER_BIN
    smoothinfer_backends_dir: Path = DEFAULT_SMOOTHINFER_BACKENDS_DIR
    system_root: Path = Path("/")
    state_db_path: Path | None = None
    models_root: Path = DEFAULT_MODELS_ROOT
    artifacts_root: Path = DEFAULT_ARTIFACTS_ROOT
    hostctl_socket_path: Path = DEFAULT_HOSTCTL_SOCKET
    session_idle_timeout_s: int = DEFAULT_SESSION_IDLE_SECONDS
    cookie_secure: bool = True
    aimee_cli_bin: Path = DEFAULT_AIMEE_CLI_BIN
    aimee_native_bin: Path = DEFAULT_AIMEE_NATIVE_BIN
    therock_root: Path = Path("/opt/smoothllm/therock")
    engine_registry: EngineRegistry | None = None
    host_inventory_override: HostInventory | None = None
    active_units_override: set[str] | None = None
    schedule_poll_interval_s: float = 0.0
    hf_discovery_api_base: str = "https://huggingface.co/api/models"


def _load_all_tuples(tuples_dir: Path) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    if not tuples_dir.is_dir():
        return found
    for path in sorted(tuples_dir.glob("*.json")):
        try:
            spec = load_tuple(path)
        except (OSError, ValueError):
            continue
        spec["_source_file"] = path.name
        found[spec["tuple_id"]] = spec
    return found


def _list_benchmarks(benchmarks_dir: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not benchmarks_dir.is_dir():
        return items
    for path in sorted(benchmarks_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        model_field = data.get("model")
        model_sha256 = model_field.get("sha256") if isinstance(model_field, dict) else None
        model_name = (
            model_field
            if isinstance(model_field, str)
            else (model_field.get("name") if isinstance(model_field, dict) else None)
        )
        system_field = data.get("system")
        kernel_release = (
            system_field.get("kernel", {}).get("release")
            if isinstance(system_field, dict) and isinstance(system_field.get("kernel"), dict)
            else None
        )
        results = data.get("results")
        summary = data.get("summary")
        if isinstance(results, list):
            result_count = len(results)
        elif isinstance(summary, dict) and isinstance(summary.get("requests_total"), int):
            result_count = summary["requests_total"]
        else:
            result_count = 0
        items.append(
            {
                "file": path.name,
                "timestamp_utc": data.get("timestamp_utc"),
                "host_idle": data.get("host_idle"),
                "kernel": kernel_release,
                "model": model_name,
                "model_sha256": model_sha256,
                "result_count": result_count,
            }
        )
    return items


_SENSITIVE_KEY_TOKENS = (
    "token",
    "secret",
    "password",
    "private_key",
    "client_key",
    "authorization",
    "cookie",
    "prompt",
    "messages",
    "invitation",
    "csrf",
)


def _redact_log_text(text: str) -> str:
    return _SECRET_REDACT_RE.sub("[REDACTED]", text)


def _redact_diagnostics_payload(value: Any) -> Any:
    """Recursively scrub secrets, bearer tokens, private keys, and prompt text."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            kl = str(k).lower()
            if any(tok in kl for tok in _SENSITIVE_KEY_TOKENS):
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = _redact_diagnostics_payload(v)
        return cleaned
    if isinstance(value, list):
        return [_redact_diagnostics_payload(item) for item in value]
    if isinstance(value, str):
        return _redact_log_text(value)
    return value


class SmoothLLMAdminServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, config: AdminConfig):
        self.config = config
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        if config.state_db_path is not None:
            db_path = Path(config.state_db_path)
            models_root = config.models_root
            artifacts_root = config.artifacts_root
            sleep_inhibit_path = config.system_root / "run/smoothllm/sleep-inhibit.json"
        else:
            self._temp_dir = tempfile.TemporaryDirectory(prefix="smoothllm-admin-")
            troot = Path(self._temp_dir.name)
            db_path = troot / "state.db"
            models_root = troot / "models"
            artifacts_root = troot / "artifacts"
            sleep_inhibit_path = troot / "sleep-inhibit.json"

        self.store = StateStore(db_path)
        active_units = self._discover_active_managed_units(config)
        self.store.reconcile_on_startup(active_units=active_units)
        self.auth = AuthManager(
            self.store,
            static_bearer_token=config.auth_token,
            idle_timeout_seconds=config.session_idle_timeout_s,
        )
        self.registry = config.engine_registry or create_default_registry()
        self.hostctl = HostCtlClient(config.hostctl_socket_path)
        self.models = ModelLibrary(
            self.store,
            models_root=models_root,
            artifacts_root=artifacts_root,
            registry=self.registry,
            aimee_native_installed=config.aimee_native_bin.is_file(),
        )
        self.scheduler = DeploymentScheduler(
            self.store,
            self.registry,
            hostctl=self.hostctl,
            sleep_inhibit_path=sleep_inhibit_path,
            wait_upstream_ready_s=(
                15.0 if config.state_db_path is not None and config.active_units_override is None else 0.0
            ),
        )
        self.scheduler.sync_sleep_state()
        self._schedule_stop = threading.Event()
        self._schedule_thread: threading.Thread | None = None
        if config.schedule_poll_interval_s > 0:
            interval = max(1.0, float(config.schedule_poll_interval_s))
            def _sched_loop() -> None:
                while not self._schedule_stop.wait(interval):
                    try:
                        self.scheduler.reconcile_schedules(self.current_host_inventory(), actor="scheduler")
                    except Exception:
                        pass
            self._schedule_thread = threading.Thread(target=_sched_loop, daemon=True)
            self._schedule_thread.start()
        super().__init__((config.host, config.port), _AdminRequestHandler)

    @staticmethod
    def _discover_active_managed_units(config: AdminConfig) -> set[str]:
        if config.active_units_override is not None:
            return set(config.active_units_override)
        if config.state_db_path is None or not shutil.which("systemctl"):
            return set()
        try:
            proc = subprocess.run(
                [
                    "systemctl",
                    "list-units",
                    "--type=service",
                    "--state=active,activating",
                    "--no-legend",
                    "--no-pager",
                    "smoothllm-deploy@*.service",
                    "smoothllm-aimee-native@*.service",
                ],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            if proc.returncode != 0:
                return set()
            units: set[str] = set()
            for line in proc.stdout.splitlines():
                parts = line.split()
                if parts and parts[0].endswith(".service"):
                    units.add(parts[0])
            return units
        except (OSError, subprocess.TimeoutExpired):
            return set()

    def current_host_inventory(self) -> HostInventory:
        if self.config.host_inventory_override is not None:
            return self.config.host_inventory_override
        snap = discover_inventory(self.config.system_root)
        staging_free: int | None = None
        try:
            root_for_disk = (
                self.models.artifacts_root
                if self.models.artifacts_root.exists()
                else self.models.artifacts_root.parent
            )
            if root_for_disk.exists():
                staging_free = shutil.disk_usage(root_for_disk).free
        except OSError:
            staging_free = None
        return build_host_inventory_from_snapshot(
            snap,
            aimee_native_binary=self.config.aimee_native_bin,
            therock_root=self.config.therock_root,
            staging_free_disk_bytes=staging_free,
        )

    def server_close(self) -> None:
        self._schedule_stop.set()
        if self._schedule_thread is not None:
            self._schedule_thread.join(timeout=2.0)
            self._schedule_thread = None
        super().server_close()
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None


def _normalize_proxy_username(principal: AuthPrincipal) -> str:
    """Normalize a SmoothLLM authenticated principal to a POSIX-safe Aimee username."""
    raw = (principal.actor or "").strip().lower()
    if not raw or raw in ("local", "bearer-admin") or raw.startswith("token:"):
        return "admin"
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", raw).strip("-_")
    if not cleaned or not re.match(r"^[a-z_]", cleaned):
        cleaned = f"u_{cleaned}" if cleaned else "admin"
    cleaned = cleaned[:32]
    if cleaned in ("root", "nobody", "daemon", "www-data", "aimee"):
        return "admin"
    return cleaned


class _AdminRequestHandler(BaseHTTPRequestHandler):
    server: SmoothLLMAdminServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(
        self,
        status: HTTPStatus | int,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON request body"})
            return None
        if not isinstance(body, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "JSON request body must be an object"})
            return None
        return body

    def _try_serve_static(self, path: str) -> bool:
        ui_dir = self.server.config.ui_dir
        if not ui_dir or not ui_dir.is_dir():
            return False
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        if ".." in rel or "\\" in rel:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid static asset path"})
            return True
        target = (ui_dir / rel).resolve()
        base = ui_dir.resolve()
        if base not in target.parents and target != base:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid static asset path"})
            return True
        if not target.is_file():
            # SPA BrowserRouter fallback for extensionless non-API routes
            if "." not in Path(rel).name and (ui_dir / "index.html").is_file():
                target = (ui_dir / "index.html").resolve()
            else:
                return False
        content_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".mjs": "application/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".ico": "image/x-icon",
            ".woff2": "font/woff2",
            ".woff": "font/woff",
        }
        ctype = content_types.get(target.suffix.lower(), "application/octet-stream")
        body = target.read_bytes()
        self.send_response(int(HTTPStatus.OK))
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)
        return True

    def _authenticate(self, *, is_mutation: bool) -> AuthPrincipal | None:
        principal, code, err = self.server.auth.authenticate_request(
            authorization_header=self.headers.get("Authorization"),
            cookie_header=self.headers.get("Cookie"),
            csrf_header=self.headers.get(CSRF_HEADER_NAME),
            is_mutation=is_mutation,
        )
        if principal is None:
            self._send_json(code, {"error": err})
            return None
        return principal

    def _require_mutations_enabled(self) -> bool:
        if not self.server.config.allow_mutations:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "mutation disabled (start smoothllm-admin with --allow-mutations)"},
            )
            return False
        return True

    # ------------------------------------------------------------------
    # GET
    # ------------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        parsed_url = urlparse(self.path)
        path = parsed_url.path.rstrip("/") or "/"
        query = parse_qs(parsed_url.query)

        if not path.startswith("/api/") and self._try_serve_static(path):
            return

        if path == "/api/v1/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "smoothllm-admin",
                    "version": __version__,
                    "mutations_enabled": self.server.config.allow_mutations,
                    "auth_required": self.server.auth.has_users_or_tokens(),
                },
            )
            return

        principal = self._authenticate(is_mutation=False)
        if principal is None:
            return

        # Internal reverse-proxy SSO verification for nginx auth_request (/aimee-app/)
        if path == "/api/v1/auth/proxy-verify":
            proxy_user = _normalize_proxy_username(principal)
            proxy_role = str(principal.role or "admin")
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("X-Auth-User", proxy_user)
            self.send_header("X-Auth-Role", proxy_role)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        # Auth session introspection
        if path == "/api/v1/auth/me":
            self._send_json(
                HTTPStatus.OK,
                {
                    "authenticated": principal.authenticated,
                    "username": principal.actor,
                    "role": principal.role,
                    "auth_method": principal.auth_method,
                    "csrf_token": principal.csrf_token,
                    "must_change_password": principal.must_change_password,
                    "auth_required": self.server.auth.has_users_or_tokens(),
                    "mutations_enabled": self.server.config.allow_mutations,
                },
            )
            return

        if path == "/api/v1/auth/tokens":
            self._send_json(HTTPStatus.OK, {"tokens": self.server.auth.list_api_tokens()})
            return

        # Existing M0.2-0.4 endpoints (preserved intact)
        if path == "/api/v1/diagnostics":
            if query.get("export", [""])[0].lower() in ("1", "true", "yes"):
                deployments_summary = [
                    {
                        "id": d["id"],
                        "alias": d["alias"],
                        "engine": d["engine"],
                        "desired_state": d["desired_state"],
                        "device_pool": d.get("device_pool", []),
                        "readiness": (d.get("runtime") or {}).get("readiness"),
                        "aimee_native_enabled": bool(
                            ((d.get("config") or {}).get("aimee_native") or {}).get("enabled", False)
                        ),
                    }
                    for d in self.server.store.list_deployments()
                ]
                bundle = {
                    "schema_version": 1,
                    "exported_at": utc_now_iso(),
                    "redacted": True,
                    "diagnostics": _redact_diagnostics_payload(collect_system_report()),
                    "apt": _redact_diagnostics_payload(inspect_apt_config()),
                    "rollback": _redact_diagnostics_payload(
                        inspect_rollback_status(snapshot_dir=self.server.config.snapshots_dir)
                    ),
                    "deployments": deployments_summary,
                    "aimee_enrollment": _redact_diagnostics_payload(
                        self.server.store.get_aimee_enrollment()
                    ),
                    "recent_audit_events": _redact_diagnostics_payload(
                        self.server.store.list_audit_events(limit=50)
                    ),
                }
                self._send_json(
                    HTTPStatus.OK,
                    bundle,
                    extra_headers={
                        "Content-Disposition": 'attachment; filename="smoothllm-diagnostics-redacted.json"'
                    },
                )
                return
            self._send_json(HTTPStatus.OK, collect_system_report())
            return

        if path == "/api/v1/manifest":
            self._send_json(HTTPStatus.OK, build_runtime_manifest())
            return

        if path == "/api/v1/topology":
            self._send_json(HTTPStatus.OK, probe_topology())
            return

        if path == "/api/v1/inventory":
            snapshot = discover_inventory(self.server.config.system_root)
            self._send_json(HTTPStatus.OK, asdict(snapshot))
            return

        if path == "/api/v1/apt":
            self._send_json(HTTPStatus.OK, inspect_apt_config())
            return

        if path == "/api/v1/network":
            self._send_json(
                HTTPStatus.OK,
                inspect_network(
                    root=self.server.config.system_root,
                    networkd_dir=self.server.config.networkd_dir,
                ),
            )
            return

        if path == "/api/v1/radiance":
            self._send_json(
                HTTPStatus.OK,
                inspect_radiance(
                    config_path=self.server.config.radiance_config_path,
                    binary_path=self.server.config.radiance_binary_path,
                ),
            )
            return

        if path == "/api/v1/smoothinfer":
            probe_live = (query.get("probe_live", ["1"])[0] != "0")
            self._send_json(
                HTTPStatus.OK,
                inspect_smoothinfer(
                    config_path=self.server.config.smoothinfer_config_path,
                    binary_path=self.server.config.smoothinfer_binary_path,
                    backends_dir=self.server.config.smoothinfer_backends_dir,
                    probe_live=probe_live,
                ),
            )
            return

        if path == "/api/v1/smoothinfer/devices":
            reprobe = (query.get("reprobe", ["0"])[0] == "1")
            self._send_json(
                HTTPStatus.OK,
                probe_smoothinfer_devices(
                    binary_path=self.server.config.smoothinfer_binary_path,
                    backends_dir=self.server.config.smoothinfer_backends_dir,
                    reprobe=reprobe,
                ),
            )
            return

        if path == "/api/v1/power":
            pstatus = probe_power_status(root=self.server.config.system_root)
            report = collect_sleep_eligibility_report(root=self.server.config.system_root)
            cfg = PowerConfig.from_file(self.server.config.power_config_path)
            elig = evaluate_sleep_eligibility(
                cfg, report, pstatus, root=self.server.config.system_root
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    **pstatus,
                    "config": cfg.to_dict(),
                    "sleep_daemon": inspect_sleep_daemon(),
                    "sleep_eligibility": elig,
                    "sleep_inhibition": compute_sleep_inhibition(self.server.store),
                    "amd_dpm_state": read_amd_dpm_state(root=self.server.config.system_root),
                    "amd_dpm_policies": sorted(AMD_DPM_POLICIES),
                    "gpu_power_caps": probe_gpu_power_caps(root=self.server.config.system_root),
                },
            )
            return

        if path == "/api/v1/rollback":
            self._send_json(
                HTTPStatus.OK,
                inspect_rollback_status(snapshot_dir=self.server.config.snapshots_dir),
            )
            return

        if path == "/api/v1/rollback/plan":
            report = collect_system_report()
            status = inspect_rollback_status(snapshot_dir=self.server.config.snapshots_dir)
            lkg = load_last_known_good(self.server.config.snapshots_dir)
            plan = build_rollback_plan(current_report=report, rollback_status=status, snapshot=lkg)
            self._send_json(HTTPStatus.OK, plan)
            return

        if path == "/api/v1/profiles":
            self._send_json(
                HTTPStatus.OK,
                {
                    "active_profile": get_active_profile(),
                    "profiles": list_profiles(search_dirs=self.server.config.profile_dirs),
                },
            )
            return

        if path == "/api/v1/tuples/recommend":
            report = collect_system_report()
            self._send_json(HTTPStatus.OK, recommend_tuples(report))
            return

        if path == "/api/v1/tuples":
            tuples = _load_all_tuples(self.server.config.tuples_dir)
            self._send_json(
                HTTPStatus.OK,
                {
                    "tuples": [
                        {
                            "tuple_id": tid,
                            "milestone": spec.get("milestone"),
                            "tier": spec.get("tier"),
                            "checked_date": spec.get("checked_date"),
                            "source_file": spec.get("_source_file"),
                        }
                        for tid, spec in tuples.items()
                    ]
                },
            )
            return

        if path.startswith("/api/v1/tuples/") and path.endswith("/verify"):
            tuple_id = path[len("/api/v1/tuples/") : -len("/verify")].strip("/")
            tuples = _load_all_tuples(self.server.config.tuples_dir)
            if tuple_id not in tuples:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown tuple '{tuple_id}'"})
                return
            report = collect_system_report()
            res = verify_system_against_tuple(report, tuples[tuple_id])
            self._send_json(HTTPStatus.OK, res.to_dict())
            return

        if path.startswith("/api/v1/tuples/") and path.endswith("/gate"):
            tuple_id = path[len("/api/v1/tuples/") : -len("/gate")].strip("/")
            tuples = _load_all_tuples(self.server.config.tuples_dir)
            if tuple_id not in tuples:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown tuple '{tuple_id}'"})
                return
            report = collect_system_report()
            topo = probe_topology()
            rb = inspect_rollback_status(snapshot_dir=self.server.config.snapshots_dir)
            gate_res = evaluate_qualification_gate(
                report=report,
                tuple_spec=tuples[tuple_id],
                topology=topo,
                rollback_status=rb,
            )
            self._send_json(HTTPStatus.OK, gate_res)
            return

        if path == "/api/v1/benchmarks":
            self._send_json(
                HTTPStatus.OK,
                {
                    "benchmarks": _list_benchmarks(self.server.config.benchmarks_dir),
                    "managed_benchmarks": self.server.store.list_benchmarks(limit=100),
                },
            )
            return

        if path.startswith("/api/v1/benchmarks/"):
            name = path[len("/api/v1/benchmarks/") :]
            if not name or "/" in name or "\\" in name or ".." in name or not name.endswith(".json"):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid benchmark filename"})
                return
            target = (self.server.config.benchmarks_dir / name).resolve()
            base_dir = self.server.config.benchmarks_dir.resolve()
            if target.parent != base_dir or not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"benchmark '{name}' not found"})
                return
            try:
                payload = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"failed to read benchmark '{name}'"},
                )
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        # Managed engines & capabilities (ADR-0002)
        if path == "/api/v1/engines":
            host = self.server.current_host_inventory()
            engines_out: list[dict[str, Any]] = []
            for adapter in self.server.registry.all():
                install = adapter.probe_installation(host)
                caps = adapter.describe_capabilities(install, host)
                cache_key = f"{adapter.engine_id}:{install.binary_sha256}:{install.plugin_manifest_hash}:{host.runtime_tuple_hash}"
                self.server.store.put_capabilities_cache(
                    cache_key=cache_key,
                    engine=adapter.engine_id,
                    binary_sha256=install.binary_sha256,
                    plugin_manifest_hash=install.plugin_manifest_hash,
                    runtime_tuple_hash=host.runtime_tuple_hash,
                    capabilities=caps.to_dict(),
                    qualification_tier=caps.highest_tier,
                )
                engines_out.append(
                    {
                        "engine_id": adapter.engine_id,
                        "installation": install.to_dict(),
                        "capabilities": caps.to_dict(),
                    }
                )
            legacy_rad = detect_legacy_radiance_setup(
                config_path=self.server.config.radiance_config_path,
                systemd_etc_dir=self.server.config.system_root / "etc/systemd/system",
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "engines": engines_out,
                    "smoothinfer": inspect_smoothinfer(
                        config_path=self.server.config.smoothinfer_config_path,
                        binary_path=self.server.config.smoothinfer_binary_path,
                        backends_dir=self.server.config.smoothinfer_backends_dir,
                        probe_live=False,
                    ),
                    "legacy_radiance": legacy_rad,
                    "package_snapshots": self.server.store.list_package_snapshots(limit=25),
                },
            )
            return

        if path.startswith("/api/v1/engines/") and path.endswith("/capabilities"):
            eng_id = path[len("/api/v1/engines/") : -len("/capabilities")].strip("/")
            try:
                adapter = self.server.registry.get(eng_id)
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            host = self.server.current_host_inventory()
            install = adapter.probe_installation(host)
            caps = adapter.describe_capabilities(install, host)
            self._send_json(
                HTTPStatus.OK,
                {"installation": install.to_dict(), "capabilities": caps.to_dict()},
            )
            return

        # Models & artifacts (M3)
        if path == "/api/v1/models":
            self._send_json(HTTPStatus.OK, {"models": self.server.store.list_models()})
            return

        if path == "/api/v1/models/discover":
            q = (query.get("q", [""])[0] or "").strip()
            try:
                lim = int(query.get("limit", ["12"])[0])
            except ValueError:
                lim = 12
            hf_tok = self.headers.get("X-HF-Token")
            try:
                res = discover_hf_models(
                    q,
                    limit=lim,
                    hf_token=hf_tok,
                    aimee_native_installed=self.server.config.aimee_native_bin.is_file(),
                    api_base=self.server.config.hf_discovery_api_base,
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_GATEWAY, {"error": f"Hugging Face discovery failed: {exc}"})
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if path.startswith("/api/v1/models/") and path.endswith("/compatibility"):
            model_id = path[len("/api/v1/models/") : -len("/compatibility")].strip("/")
            if "/" in model_id or not model_id:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})
                return
            model = self.server.store.get_model(model_id)
            if not model:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"model '{model_id}' not found"})
                return
            host = self.server.current_host_inventory()
            mrec = ModelRecord.from_dict(model)
            compat: dict[str, Any] = {}
            for adapter in self.server.registry.all():
                inst = adapter.probe_installation(host)
                compat[adapter.engine_id] = adapter.inspect_model(mrec, inst, host).to_dict()
            self._send_json(HTTPStatus.OK, {"model_id": model_id, "compatibility": compat})
            return

        if path.startswith("/api/v1/models/"):
            model_id = path[len("/api/v1/models/") :].strip("/")
            if "/" in model_id:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})
                return
            model = self.server.store.get_model(model_id)
            if not model:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"model '{model_id}' not found"})
                return
            host = self.server.current_host_inventory()
            mrec = ModelRecord.from_dict(model)
            compat: dict[str, Any] = {}
            for adapter in self.server.registry.all():
                inst = adapter.probe_installation(host)
                compat[adapter.engine_id] = adapter.inspect_model(mrec, inst, host).to_dict()
            self._send_json(
                HTTPStatus.OK,
                {
                    "model": model,
                    "compatibility": compat,
                    "artifacts": self.server.store.list_artifacts(parent_model_id=model_id),
                },
            )
            return

        if path == "/api/v1/artifacts":
            self._send_json(
                HTTPStatus.OK,
                {
                    "artifacts": self.server.store.list_artifacts(),
                    "reclaim_preview": self.server.models.preview_reclaim(),
                },
            )
            return

        # Deployments (M2/M4)
        if path == "/api/v1/deployments":
            self._send_json(
                HTTPStatus.OK,
                {
                    "deployments": self.server.store.list_deployments(),
                    "reservations": self.server.store.list_active_reservations(),
                },
            )
            return

        if path.startswith("/api/v1/deployments/") and path.endswith("/health"):
            dep_id = path[len("/api/v1/deployments/") : -len("/health")].strip("/")
            if "/" in dep_id or not dep_id:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})
                return
            try:
                res = self.server.scheduler.probe_deployment_health(dep_id)
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if path.startswith("/api/v1/deployments/") and path.endswith("/logs"):
            dep_id = path[len("/api/v1/deployments/") : -len("/logs")].strip("/")
            if "/" in dep_id or not dep_id:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})
                return
            try:
                lines_n = int(query.get("lines", ["100"])[0])
            except ValueError:
                lines_n = 100
            try:
                res = self.server.scheduler.get_deployment_logs(dep_id, lines=lines_n)
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/api/v1/packages/snapshots":
            eng_filter = query.get("engine", [None])[0]
            self._send_json(
                HTTPStatus.OK,
                {"snapshots": self.server.store.list_package_snapshots(engine=eng_filter, limit=50)},
            )
            return

        if path.startswith("/api/v1/deployments/"):
            dep_id = path[len("/api/v1/deployments/") :].strip("/")
            if "/" in dep_id:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})
                return
            dep = self.server.store.get_deployment(dep_id)
            if not dep:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"deployment '{dep_id}' not found"})
                return
            self._send_json(HTTPStatus.OK, {"deployment": dep})
            return

        # Scheduling & resources (M4)
        if path == "/api/v1/scheduling/resources":
            host = self.server.current_host_inventory()
            reservations = self.server.store.list_active_reservations()
            res_by_dev: dict[str, int] = {}
            for r in reservations:
                res_by_dev[r["device_id"]] = res_by_dev.get(r["device_id"], 0) + int(
                    r["reserved_vram_bytes"]
                )
            devices_view = []
            for dev in host.devices:
                reserved = res_by_dev.get(dev.device_id, 0)
                avail = (
                    max(0, dev.free_vram_bytes - reserved)
                    if dev.free_vram_bytes is not None
                    else None
                )
                devices_view.append(
                    {
                        **dev.to_dict(),
                        "used_vram_bytes": dev.unmanaged_used_bytes,
                        "reserved_vram_bytes": reserved,
                        "available_for_admission_bytes": avail,
                    }
                )
            self._send_json(
                HTTPStatus.OK,
                {
                    "devices": devices_view,
                    "total_ram_bytes": host.total_ram_bytes,
                    "available_ram_bytes": host.available_ram_bytes,
                    "reservations": reservations,
                    "sleep_inhibition": compute_sleep_inhibition(self.server.store),
                },
            )
            return

        if path == "/api/v1/scheduling/sleep-inhibit":
            self._send_json(HTTPStatus.OK, compute_sleep_inhibition(self.server.store))
            return

        if path == "/api/v1/schedules":
            scheds = self.server.store.list_schedules()
            enriched = [{**s, "evaluation": evaluate_schedule_window(s)} for s in scheds]
            self._send_json(HTTPStatus.OK, {"schedules": enriched})
            return

        # Operations & logs (ADR-0001)
        if path == "/api/v1/operations":
            active_only = query.get("active", ["0"])[0] in ("1", "true", "yes")
            self._send_json(
                HTTPStatus.OK,
                {"operations": self.server.store.list_operations(active_only=active_only)},
            )
            return

        if path.startswith("/api/v1/operations/") and path.endswith("/logs"):
            op_id = path[len("/api/v1/operations/") : -len("/logs")].strip("/")
            op = self.server.store.get_operation(op_id)
            if not op:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"operation '{op_id}' not found"})
                return

            def _read_op_log(current_op: dict[str, Any]) -> str:
                if current_op.get("log_path") and Path(current_op["log_path"]).is_file():
                    return _redact_log_text(
                        Path(current_op["log_path"]).read_text(encoding="utf-8", errors="replace")
                    )
                return _redact_log_text(
                    f"[{current_op['updated_at']}] {current_op['kind']} ({current_op['state']}): {current_op['progress_message']}\n"
                    + (
                        f"ERROR {current_op['error_code']}: {current_op['error_summary']}\n"
                        if current_op.get("error_summary")
                        else ""
                    )
                )

            stream_param = query.get("stream", [""])[0].strip().lower()
            accept_hdr = self.headers.get("Accept", "").lower()
            stream_mode = stream_param in ("1", "true", "yes") or (
                "text/event-stream" in accept_hdr and stream_param not in ("0", "false", "no")
            )
            if not stream_mode:
                self._send_json(
                    HTTPStatus.OK,
                    {"operation_id": op_id, "redacted": True, "logs": _read_op_log(op)},
                )
                return

            max_ticks = min(60, max(1, int(query.get("ticks", ["5"])[0])))
            interval_s = min(10.0, max(0.05, float(query.get("interval", ["1"])[0])))
            self.send_response(int(HTTPStatus.OK))
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            prev_text = ""
            try:
                for tick in range(max_ticks):
                    cur_op = self.server.store.get_operation(op_id) or op
                    cur_text = _read_op_log(cur_op)
                    delta = cur_text[len(prev_text) :] if cur_text.startswith(prev_text) else cur_text
                    prev_text = cur_text
                    payload = {
                        "operation_id": op_id,
                        "state": cur_op["state"],
                        "redacted": True,
                        "logs": cur_text,
                        "delta": delta,
                    }
                    self.wfile.write(
                        f"event: log\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n".encode("utf-8")
                    )
                    self.wfile.flush()
                    terminal = cur_op["state"] in ("succeeded", "failed", "cancelled")
                    if terminal or tick + 1 >= max_ticks:
                        done_payload = {"operation_id": op_id, "state": cur_op["state"]}
                        self.wfile.write(
                            f"event: done\ndata: {json.dumps(done_payload, separators=(',', ':'))}\n\n".encode("utf-8")
                        )
                        self.wfile.flush()
                        break
                    time.sleep(interval_s)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return

        if path.startswith("/api/v1/operations/"):
            op_id = path[len("/api/v1/operations/") :].strip("/")
            op = self.server.store.get_operation(op_id)
            if not op:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"operation '{op_id}' not found"})
                return
            self._send_json(HTTPStatus.OK, {"operation": op})
            return

        # SSE stream (ADR-0001 §3): single snapshot by default, streaming when ?stream=1
        if path == "/api/v1/events":
            stream_mode = query.get("stream", ["0"])[0] in ("1", "true", "yes")
            max_ticks = min(60, max(1, int(query.get("ticks", ["5"])[0]))) if stream_mode else 1
            interval_s = min(10.0, max(0.05, float(query.get("interval", ["2"])[0]))) if stream_mode else 0.0

            def _snapshot_bytes() -> bytes:
                payload = {
                    "operations": self.server.store.list_operations(limit=25),
                    "deployments": self.server.store.list_deployments(),
                    "sleep_inhibition": compute_sleep_inhibition(self.server.store),
                }
                return f"event: snapshot\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n".encode("utf-8")

            if not stream_mode:
                chunk = _snapshot_bytes()
                self.send_response(int(HTTPStatus.OK))
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                self.wfile.flush()
                return

            self.send_response(int(HTTPStatus.OK))
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for tick in range(max_ticks):
                    self.wfile.write(_snapshot_bytes())
                    self.wfile.flush()
                    if tick + 1 < max_ticks:
                        time.sleep(interval_s)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return

        # First-class Aimee & Aimee Native (ADR-0007)
        if path == "/api/v1/aimee":
            enr = self.server.store.get_aimee_enrollment()
            mtls_override: dict[str, Any] | None = None
            if self.server.hostctl.is_available():
                try:
                    hres = self.server.hostctl.call(
                        {"action": "verify_aimee_mtls", "profile_dir": enr.get("profile_dir")}
                    )
                    if hres.get("ok"):
                        mtls_override = {k: v for k, v in hres.items() if k != "ok"}
                except Exception:
                    mtls_override = None
            status = inspect_aimee_status(
                enrollment=enr,
                aimee_cli_bin=self.server.config.aimee_cli_bin,
                aimee_native_bin=self.server.config.aimee_native_bin,
                mtls_override=mtls_override,
            )
            bridges = [
                {
                    "deployment_id": d["id"],
                    "alias": d["alias"],
                    "engine": d["engine"],
                    "unit": (d.get("runtime") or {}).get("aimee_native_unit", ""),
                    "health": (d.get("runtime") or {}).get("aimee_native_health", "disabled"),
                }
                for d in self.server.store.list_deployments()
                if (d.get("config") or {}).get("aimee_native", {}).get("enabled")
            ]
            status["active_bridges"] = bridges
            self._send_json(HTTPStatus.OK, status)
            return

        if path == "/api/v1/aimee/models":
            self._send_json(
                HTTPStatus.OK,
                {"supported_models": [m.to_dict() for m in SUPPORTED_AIMEE_MODELS]},
            )
            return

        if path == "/api/v1/audit":
            self._send_json(HTTPStatus.OK, {"events": self.server.store.list_audit_events(limit=100)})
            return

        if path == "/api/v1/gateway/routes":
            routes = []
            for d in self.server.store.list_deployments():
                cfg = d.get("config") or {}
                port = int(cfg.get("listen_port") or 8000)
                an_cfg = cfg.get("aimee_native") if isinstance(cfg.get("aimee_native"), dict) else {}
                an_enabled = bool(an_cfg.get("enabled"))
                an_port = int(an_cfg.get("listen_port") or default_aimee_native_port(port))
                routes.append(
                    {
                        "deployment_id": d["id"],
                        "alias": d["alias"],
                        "engine": d["engine"],
                        "readiness": (d.get("runtime") or {}).get("readiness", "stopped"),
                        "direct_endpoint": f"http://127.0.0.1:{port}/v1",
                        "aimee_native_enabled": an_enabled,
                        "managed_endpoint": f"http://127.0.0.1:{an_port}/v1" if an_enabled else f"http://127.0.0.1:{port}/v1",
                        "gateway_endpoint": "/v1",
                        "gateway_loopback": "http://127.0.0.1:8421/v1",
                    }
                )
            self._send_json(HTTPStatus.OK, {"routes": routes})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})

    # ------------------------------------------------------------------
    # POST
    # ------------------------------------------------------------------

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/")

        # Unauthenticated browser login endpoint
        if path == "/api/v1/auth/login":
            body = self._read_json_body()
            if body is None:
                return
            username = str(body.get("username") or "")
            password = str(body.get("password") or "")
            try:
                raw_session, payload = self.server.auth.login(username, password)
            except PermissionError as exc:
                self._send_json(HTTPStatus.UNAUTHORIZED, {"error": str(exc)})
                return
            cookie_hdr = build_session_cookie_header(
                raw_session,
                max_age=self.server.config.session_idle_timeout_s,
                secure=self.server.config.cookie_secure,
            )
            self._send_json(HTTPStatus.OK, payload, extra_headers={"Set-Cookie": cookie_hdr})
            return

        # Non-mutating read-only POST previews (still require auth, do not require --allow-mutations)
        is_readonly_post = path in (
            "/api/v1/deployments/preview",
            "/api/v1/recommendations/engine",
            "/api/v1/hardware/heterogeneous-amd/plan",
            "/api/v1/hardware/heterogeneous-amd/gate",
            "/api/v1/gateway/test",
            "/api/v1/auth/logout",
        )
        principal = self._authenticate(is_mutation=not is_readonly_post)
        if principal is None:
            return

        if path == "/api/v1/auth/logout":
            raw_sess = parse_session_cookie(self.headers.get("Cookie"))
            self.server.auth.logout(raw_sess)
            clear_hdr = build_session_cookie_header("", max_age=0, secure=self.server.config.cookie_secure)
            self._send_json(HTTPStatus.OK, {"ok": True}, extra_headers={"Set-Cookie": clear_hdr})
            return

        if path == "/api/v1/deployments/preview":
            body = self._read_json_body()
            if body is None:
                return
            try:
                intent = DeploymentIntent.from_dict(body)
                model_dict = self.server.store.get_model(intent.model_id)
                if model_dict:
                    model = ModelRecord.from_dict(model_dict)
                elif isinstance(body.get("model"), dict):
                    model = ModelRecord.from_dict(body["model"])
                else:
                    raise KeyError(f"model '{intent.model_id}' not found")
                host = self.server.current_host_inventory()
                res = self.server.scheduler.preview_deployment(
                    intent, model, host, mutex_group=str(body.get("mutex_group") or "")
                )
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except (ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/api/v1/recommendations/engine":
            body = self._read_json_body()
            if body is None:
                return
            model_id = str(body.get("model_id") or "")
            model_dict = self.server.store.get_model(model_id)
            if model_dict:
                model = ModelRecord.from_dict(model_dict)
            elif isinstance(body.get("model"), dict):
                model = ModelRecord.from_dict(body["model"])
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"model '{model_id}' not found"})
                return
            host = self.server.current_host_inventory()
            try:
                res = recommend_engine_for_model(
                    store=self.server.store,
                    registry=self.server.registry,
                    model=model,
                    host=host,
                    device_pool=body.get("device_pool"),
                    max_tokens_per_seq=int(body.get("max_tokens_per_seq") or 8192),
                    max_num_seqs=int(body.get("max_num_seqs") or 1),
                    kv_cache_dtype=str(body.get("kv_cache_dtype") or "q8_0"),
                    preference=str(body.get("preference") or "throughput"),
                    manual_override_engine=body.get("manual_override_engine"),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/api/v1/hardware/heterogeneous-amd/plan":
            body = self._read_json_body()
            if body is None:
                return
            host = self.server.current_host_inventory()
            raw_devices = body.get("devices")
            if isinstance(raw_devices, list) and raw_devices:
                devices = [
                    HostDevice(
                        device_id=str(d.get("device_id") or ""),
                        vendor=str(d.get("vendor") or "amd"),
                        arch=d.get("arch"),
                        name=str(d.get("name") or ""),
                        total_vram_bytes=d.get("total_vram_bytes"),
                        free_vram_bytes=d.get("free_vram_bytes", d.get("total_vram_bytes")),
                    )
                    for d in raw_devices
                    if isinstance(d, dict)
                ]
            else:
                pool = body.get("device_pool")
                if isinstance(pool, list) and pool:
                    dev_map = host.devices_by_id()
                    devices = [dev_map[d] for d in pool if d in dev_map]
                else:
                    devices = [d for d in host.devices if d.vendor == "amd"]
            plugins = set(body.get("installed_kernel_plugins") or [])
            if not plugins:
                rad = self.server.registry.get("radiance")
                rad_inst = rad.probe_installation(host)
                plugins = set(rad_inst.plugins.get("kernels") or [])
            gib = 1024 ** 3
            try:
                plan = plan_heterogeneous_amd(
                    devices=devices,
                    installed_kernel_plugins=plugins,
                    model_id=str(body.get("model_id") or "qwen4-35b-a3b"),
                    total_experts=int(body.get("total_experts") or 128),
                    trunk_vram_bytes=int(body.get("trunk_vram_bytes") or int(6 * gib)),
                    kv_cache_bytes=int(body.get("kv_cache_bytes") or int(24 * gib)),
                    total_expert_weight_bytes=int(body.get("total_expert_weight_bytes") or int(32 * gib)),
                    quantization=body.get("quantization", "q8_0"),
                    kv_cache_dtype=str(body.get("kv_cache_dtype") or "q8_0"),
                    therock_installed=bool(body.get("therock_installed", self.server.config.therock_root.is_dir())),
                    requested_ops=tuple(str(x) for x in (body.get("requested_ops") or ())),
                )
            except (ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, plan.to_dict())
            return

        if path == "/api/v1/hardware/heterogeneous-amd/gate":
            body = self._read_json_body()
            if body is None:
                return
            self._send_json(HTTPStatus.OK, evaluate_mi50_expansion_gate(body))
            return

        if path == "/api/v1/gateway/test":
            body = self._read_json_body()
            if body is None:
                return
            dep_id = str(body.get("deployment_id") or "").strip()
            dep = self.server.store.get_deployment(dep_id) if dep_id else None
            if not dep:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"deployment '{dep_id}' not found"})
                return
            cfg = dep.get("config") or {}
            port = int(cfg.get("listen_port") or 8000)
            an_cfg = cfg.get("aimee_native") if isinstance(cfg.get("aimee_native"), dict) else {}
            an_enabled = bool(an_cfg.get("enabled"))
            an_port = int(an_cfg.get("listen_port") or default_aimee_native_port(port))
            use_direct = bool(body.get("use_direct", False))
            target_port = port if (use_direct or not an_enabled) else an_port
            url = f"http://127.0.0.1:{target_port}/v1/chat/completions"
            prompt_text = str(body.get("prompt") or "Reply with OK.")[:512]
            req_payload = {
                "model": dep["alias"],
                "messages": [{"role": "user", "content": prompt_text}],
                "max_tokens": min(64, max(1, int(body.get("max_tokens") or 16))),
                "stream": False,
            }
            req_headers: dict[str, str] = {"Content-Type": "application/json"}
            for field_name, header_name, max_len in (
                ("persona", "X-Aimee-Persona", 128),
                ("role", "X-Aimee-Role", 128),
                ("project", "X-Aimee-Project", 128),
                ("workspace", "X-Aimee-Workspace", 256),
                ("cwd", "X-Aimee-Cwd", 512),
            ):
                val = body.get(field_name)
                if isinstance(val, str):
                    cleaned = val.replace("\r", "").replace("\n", "").strip()
                    if cleaned:
                        req_headers[header_name] = cleaned[:max_len]
            t0 = time.monotonic()
            import urllib.error as _uerr
            import urllib.request as _ureq
            try:
                req = _ureq.Request(
                    url,
                    data=json.dumps(req_payload).encode("utf-8"),
                    headers=req_headers,
                    method="POST",
                )
                with _ureq.urlopen(req, timeout=5.0) as resp:
                    status_code = int(getattr(resp, "status", 200))
                    raw_out = resp.read(4096).decode("utf-8", errors="replace")
                ok_probe = 200 <= status_code < 300
            except _uerr.HTTPError as exc:
                try:
                    status_code = int(exc.code)
                    raw_out = exc.read(2048).decode("utf-8", errors="replace")
                finally:
                    exc.close()
                ok_probe = False
            except OSError as exc:
                status_code = 0
                raw_out = str(exc)
                ok_probe = False
            latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": ok_probe,
                    "deployment_id": dep_id,
                    "alias": dep["alias"],
                    "target_url": url,
                    "via_aimee_native": an_enabled and not use_direct,
                    "status_code": status_code,
                    "fail_closed_503": status_code == 503,
                    "latency_ms": latency_ms,
                    "forwarded_headers": [k for k in req_headers if k.startswith("X-Aimee-")],
                    "response_preview": _redact_log_text(raw_out[:1024]),
                },
            )
            return

        # Route existence check before mutation guard (keeps unknown POST -> 404 per test_admin.py)
        known_mutating = self._match_mutating_post(path)
        if not known_mutating:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})
            return

        if not self._require_mutations_enabled():
            return

        body = self._read_json_body()
        if body is None:
            return

        # Password change & API token creation
        if path == "/api/v1/auth/password":
            try:
                res = self.server.auth.change_password(
                    principal.actor,
                    str(body.get("current_password") or ""),
                    str(body.get("new_password") or ""),
                )
            except PermissionError as exc:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor, source="api", action="auth.password.change", target_id=principal.actor
            )
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/api/v1/auth/tokens":
            try:
                raw_tok, meta = self.server.auth.create_api_token(
                    str(body.get("name") or ""), actor=principal.actor
                )
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor, source="api", action="auth.token.create", target_id=meta["id"]
            )
            self._send_json(HTTPStatus.CREATED, {**meta, "token": raw_tok})
            return

        # Engines install / upgrade via hostctl with pre-upgrade SQLite snapshot (ADR-0003 §3)
        if path.startswith("/api/v1/engines/") and path.endswith("/install"):
            eng_id = path[len("/api/v1/engines/") : -len("/install")].strip("/")
            pkgs = body.get("packages") or [f"smoothllm-backend-{eng_id}"]
            subaction = str(body.get("action") or "install")
            dry_run = bool(body.get("dry_run", False))
            try:
                validated = [validate_apt_package(str(p)) for p in pkgs]
            except (PermissionError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            dep_revs = {
                d["id"]: int(d["revision"])
                for d in self.server.store.list_deployments()
                if d["engine"] == eng_id
            }
            art_ids = [
                a["id"] for a in self.server.store.list_artifacts() if a["engine"] == eng_id
            ]
            if dry_run or not self.server.hostctl.is_available():
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "dry_run": True,
                        "action": subaction,
                        "packages": validated,
                        "would_snapshot_deployments": dep_revs,
                        "would_snapshot_artifacts": art_ids,
                        "hostctl_available": self.server.hostctl.is_available(),
                    },
                )
                return
            ver_res = self.server.hostctl.call({"action": "dpkg_versions", "packages": validated})
            prev_versions = ver_res.get("versions") if isinstance(ver_res.get("versions"), dict) else {}
            snapshot = self.server.store.create_package_snapshot(
                engine=eng_id,
                packages=validated,
                package_versions=prev_versions,
                deployment_revisions=dep_revs,
                artifact_ids=art_ids,
                notes=f"Pre-{subaction} snapshot",
                actor=principal.actor,
            )
            res = self.server.hostctl.call(
                {"action": "apt", "subaction": subaction, "packages": validated, "dry_run": False}
            )
            self.server.store.invalidate_capabilities_cache(eng_id)
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action=f"engine.{subaction}",
                target_id=eng_id,
                dry_run=dry_run,
                outcome="ok" if res.get("ok") else "failed",
                detail={"packages": validated, "snapshot_id": snapshot["id"]},
            )
            self._send_json(
                HTTPStatus.OK if res.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR,
                {**res, "snapshot": snapshot},
            )
            return

        # Generate/refresh smooth-radiance architecture kernel tuning DB via rad-tune
        if path == "/api/v1/engines/radiance/tune":
            dry_run = bool(body.get("dry_run", False))
            arch = str(body.get("arch") or "").strip().lower()
            if not arch:
                host = self.server.current_host_inventory()
                arch = next((str(d.arch).lower() for d in host.devices if d.vendor == "amd" and d.arch), "")
            if not arch:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "No AMD GPU architecture detected; pass explicit 'arch' (e.g. 'gfx1100')."},
                )
                return
            if not self.server.hostctl.is_available():
                from smoothllm.adapters.radiance import plan_rad_tune_command

                try:
                    plan = plan_rad_tune_command(arch=arch)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "dry_run": True, "hostctl_available": False, **plan},
                )
                return
            res = self.server.hostctl.call({"action": "rad_tune", "arch": arch, "dry_run": dry_run})
            self._send_json(
                HTTPStatus.OK if res.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR,
                res,
            )
            return

        # Engine package + config atomic rollback from SQLite snapshot (ADR-0003 §3)
        if path.startswith("/api/v1/engines/") and path.endswith("/rollback"):
            eng_id = path[len("/api/v1/engines/") : -len("/rollback")].strip("/")
            dry_run = bool(body.get("dry_run", False))
            snap_id = body.get("snapshot_id")
            if snap_id:
                snap = self.server.store.get_package_snapshot(str(snap_id))
            else:
                snaps = self.server.store.list_package_snapshots(engine=eng_id, limit=1)
                snap = snaps[0] if snaps else None
            if not snap:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": f"no package snapshot found for engine '{eng_id}'"},
                )
                return
            pkg_versions = snap.get("package_versions") or {}
            raw_specs = [f"{p}={v}" for p, v in sorted(pkg_versions.items()) if v] or list(snap.get("packages") or [])
            try:
                specs = [validate_apt_package_spec(s) for s in raw_specs]
            except (PermissionError, ValueError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            rollback_deps = bool(body.get("rollback_deployments", True))
            if dry_run or not self.server.hostctl.is_available():
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "dry_run": True,
                        "snapshot": snap,
                        "rollback_specs": specs,
                        "would_rollback_deployments": snap.get("deployment_revisions") if rollback_deps else {},
                        "hostctl_available": self.server.hostctl.is_available(),
                    },
                )
                return
            res = self.server.hostctl.call(
                {"action": "apt", "subaction": "rollback", "packages": specs, "dry_run": False}
            )
            rolled_back_deps: list[str] = []
            if res.get("ok") and rollback_deps:
                for dep_id, rev in (snap.get("deployment_revisions") or {}).items():
                    try:
                        self.server.store.rollback_deployment(
                            str(dep_id), target_revision=int(rev), actor=principal.actor
                        )
                        rolled_back_deps.append(str(dep_id))
                    except (KeyError, ValueError):
                        pass
            self.server.store.invalidate_capabilities_cache(eng_id)
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="engine.rollback",
                target_id=eng_id,
                dry_run=dry_run,
                outcome="ok" if res.get("ok") else "failed",
                detail={"snapshot_id": snap["id"], "specs": specs, "rolled_back_deployments": rolled_back_deps},
            )
            self._send_json(
                HTTPStatus.OK if res.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR,
                {**res, "snapshot": snap, "rolled_back_deployments": rolled_back_deps},
            )
            return

        # Models import / download / prepare / artifacts reclaim
        if path == "/api/v1/models/import":
            try:
                model = self.server.models.import_local(
                    str(body.get("local_path") or ""),
                    name=body.get("name"),
                    source_uri=body.get("source_uri"),
                    revision=str(body.get("revision") or ""),
                    license_name=str(body.get("license") or ""),
                    quantization=str(body.get("quantization") or ""),
                    extra_metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
                )
            except (FileNotFoundError, ValueError, OSError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor, source="api", action="model.import", target_id=model["id"]
            )
            self._send_json(HTTPStatus.CREATED, {"model": model})
            return

        if path == "/api/v1/models/download":
            dry_run = bool(body.get("dry_run", False))
            run_async = bool(body.get("async", False)) and not dry_run
            source_uri = str(body.get("source_uri") or "")
            revision = str(body.get("revision") or "main")
            if run_async:
                try:
                    self.server.models.download_model(source_uri, revision=revision, dry_run=True)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                    return
                op = self.server.store.create_operation(
                    kind="download",
                    target_id=source_uri,
                    state="queued",
                    progress_message=f"Queued download for {source_uri}",
                )
                self.server.scheduler.sync_sleep_state()

                def _bg_download() -> None:
                    try:
                        self.server.scheduler.sync_sleep_state()
                        self.server.models.download_model(
                            source_uri,
                            name=body.get("name"),
                            revision=revision,
                            license_name=str(body.get("license") or ""),
                            hf_token=body.get("hf_token"),
                            expected_sha256=body.get("expected_sha256"),
                            extra_metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
                            dry_run=False,
                            operation_id=op["id"],
                        )
                    except Exception as exc:
                        cur = self.server.store.get_operation(op["id"])
                        if cur and cur["state"] not in ("failed", "cancelled"):
                            self.server.store.update_operation(
                                op["id"], state="failed", error_code="download_error", error_summary=str(exc)
                            )
                    finally:
                        self.server.scheduler.sync_sleep_state()

                threading.Thread(target=_bg_download, daemon=True).start()
                self.server.store.record_audit_event(
                    actor=principal.actor,
                    source="api",
                    action="model.download.queued",
                    target_id=source_uri,
                )
                self._send_json(HTTPStatus.ACCEPTED, {"operation": op, "queued": True})
                return
            try:
                res = self.server.models.download_model(
                    source_uri,
                    name=body.get("name"),
                    revision=revision,
                    license_name=str(body.get("license") or ""),
                    hf_token=body.get("hf_token"),
                    expected_sha256=body.get("expected_sha256"),
                    extra_metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
                    dry_run=dry_run,
                )
            except (ValueError, OSError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.server.scheduler.sync_sleep_state()
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="model.download",
                target_id=source_uri,
                dry_run=dry_run,
            )
            self._send_json(HTTPStatus.OK, res)
            return

        if path.startswith("/api/v1/models/") and path.endswith("/prepare"):
            model_id = path[len("/api/v1/models/") : -len("/prepare")].strip("/")
            dry_run = bool(body.get("dry_run", False))
            run_async = bool(body.get("async", False)) and not dry_run
            eng_name = str(body.get("engine") or "radiance")
            quant = str(body.get("quantization") or "q8_0")
            arch = str(body.get("target_arch") or "gfx1100")
            conv_ver = str(body.get("converter_version") or "1")
            opts = body.get("options") if isinstance(body.get("options"), dict) else None
            if run_async:
                if not self.server.store.get_model(model_id):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"model '{model_id}' not found"})
                    return
                op = self.server.store.create_operation(
                    kind="convert",
                    target_id=model_id,
                    state="queued",
                    progress_message=f"Queued {eng_name} artifact preparation for {model_id}",
                )
                self.server.scheduler.sync_sleep_state()

                def _bg_prepare() -> None:
                    try:
                        self.server.scheduler.sync_sleep_state()
                        self.server.models.prepare_artifact(
                            model_id,
                            engine=eng_name,
                            quantization=quant,
                            target_arch=arch,
                            converter_version=conv_ver,
                            options=opts,
                            dry_run=False,
                            operation_id=op["id"],
                        )
                    except Exception as exc:
                        cur = self.server.store.get_operation(op["id"])
                        if cur and cur["state"] not in ("failed", "cancelled"):
                            self.server.store.update_operation(
                                op["id"], state="failed", error_code="conversion_failed", error_summary=str(exc)
                            )
                    finally:
                        self.server.scheduler.sync_sleep_state()

                threading.Thread(target=_bg_prepare, daemon=True).start()
                self.server.store.record_audit_event(
                    actor=principal.actor,
                    source="api",
                    action="model.prepare.queued",
                    target_id=model_id,
                    detail={"engine": eng_name},
                )
                self._send_json(HTTPStatus.ACCEPTED, {"operation": op, "queued": True})
                return
            try:
                res = self.server.models.prepare_artifact(
                    model_id,
                    engine=eng_name,
                    quantization=quant,
                    target_arch=arch,
                    converter_version=conv_ver,
                    options=opts,
                    dry_run=dry_run,
                )
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except (ValueError, OSError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.server.scheduler.sync_sleep_state()
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="model.prepare",
                target_id=model_id,
                dry_run=dry_run,
                detail={"engine": eng_name},
            )
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/api/v1/artifacts/reclaim":
            res = self.server.models.reclaim_unused_artifacts(dry_run=bool(body.get("dry_run", False)))
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="artifact.reclaim",
                target_id="artifacts",
                dry_run=bool(body.get("dry_run", False)),
            )
            self._send_json(HTTPStatus.OK, res)
            return

        # Deployments create / adopt / start / stop / drain / rollback
        if path == "/api/v1/deployments":
            try:
                intent = DeploymentIntent.from_dict(body)
                model_dict = self.server.store.get_model(intent.model_id)
                if not model_dict:
                    raise KeyError(f"model '{intent.model_id}' not found")
                host = self.server.current_host_inventory()
                mutex_group = str(body.get("mutex_group") or "").strip()
                preview = self.server.scheduler.preview_deployment(
                    intent, ModelRecord.from_dict(model_dict), host, mutex_group=mutex_group
                )
                if not preview["launch_spec"]["valid"]:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid deployment config", **preview})
                    return
                if bool(body.get("dry_run", False)):
                    self._send_json(HTTPStatus.OK, {"dry_run": True, **preview})
                    return
                eff_cfg = (preview["launch_spec"].get("effective_config") or {})
                saved_cfg = {
                    "max_tokens_per_seq": intent.max_tokens_per_seq,
                    "max_num_seqs": intent.max_num_seqs,
                    "kv_cache_dtype": intent.kv_cache_dtype,
                    "listen_port": intent.listen_port,
                    "backend": intent.backend,
                    "quantization": intent.quantization,
                    "aimee_native": preview["resource_plan"]["aimee_native_policy"],
                    "extra_options": intent.extra_options,
                    **({"unix_socket": eff_cfg["unix_socket"]} if eff_cfg.get("unix_socket") else {}),
                    **({"replica_group": eff_cfg["replica_group"]} if eff_cfg.get("replica_group") else {}),
                    **({"mutex_group": mutex_group} if mutex_group else {}),
                }
                dep = self.server.store.save_deployment(
                    deployment_id=body.get("id") or body.get("deployment_id"),
                    alias=intent.alias,
                    model_id=intent.model_id,
                    engine=intent.engine_id,
                    config=saved_cfg,
                    device_pool=list(intent.device_pool),
                    rendered_spec=preview["launch_spec"],
                    priority=int(body.get("priority", 50)),
                    startup_policy=str(body.get("startup_policy", "manual")),
                    wake_policy=str(body.get("wake_policy", "keep_stopped")),
                    desired_state="validated",
                    mutex_group=mutex_group,
                    actor=principal.actor,
                )
                self.server.store.record_audit_event(
                    actor=principal.actor,
                    source="api",
                    action="deployment.create",
                    target_id=dep["id"],
                    detail={"engine": dep["engine"], "alias": dep["alias"]},
                )
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.CREATED, {"deployment": dep, **preview})
            return

        if path == "/api/v1/deployments/adopt-radiance":
            dry_run = bool(body.get("dry_run", False))
            cfg_path = self.server.config.radiance_config_path
            if not cfg_path.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"legacy Radiance config not found: {cfg_path}"})
                return
            raw = cfg_path.read_text(encoding="utf-8", errors="replace")
            parsed_all = parse_radiance_yaml_all_models(raw)
            models_map = parsed_all.get("models") or {}
            if not models_map:
                models_map = {"radiance-default": parsed_all.get("top_level") or {}}
            if dry_run:
                self._send_json(
                    HTTPStatus.OK,
                    {"dry_run": True, "config_path": str(cfg_path), "models_detected": list(models_map.keys())},
                )
                return
            snap = snapshot_radiance_config(cfg_path)
            adopted: list[dict[str, Any]] = []
            for m_alias, m_cfg in models_map.items():
                m_rec = self.server.store.upsert_model(
                    {
                        "id": f"mdl-adopted-{m_alias}",
                        "name": m_alias,
                        "source_uri": f"radiance://{cfg_path}#{m_alias}",
                        "local_path": str(m_cfg.get("model") or ""),
                        "metadata": {"format": "rad", **m_cfg},
                    }
                )
                dep = self.server.store.save_deployment(
                    deployment_id=f"dep-adopted-{m_alias}",
                    alias=m_alias,
                    model_id=m_rec["id"],
                    engine="radiance",
                    config={
                        "max_tokens_per_seq": int(m_cfg.get("max-model-len") or 8192),
                        "max_num_seqs": int(m_cfg.get("max-num-seqs") or 1),
                        "kv_cache_dtype": str(m_cfg.get("kv-cache-dtype") or "i8"),
                        "listen_port": int((parsed_all.get("server") or {}).get("port") or 8000),
                    },
                    device_pool=[d.device_id for d in self.server.current_host_inventory().devices if d.vendor == "amd"],
                    actor=principal.actor,
                )
                adopted.append(dep)
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="deployment.adopt_radiance",
                target_id=str(cfg_path),
                detail={"count": len(adopted)},
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "snapshot_path": str(snap) if snap else None,
                    "adopted_deployments": adopted,
                },
            )
            return

        if path.startswith("/api/v1/deployments/") and path.endswith("/start"):
            dep_id = path[len("/api/v1/deployments/") : -len("/start")].strip("/")
            try:
                res = self.server.scheduler.start_deployment(
                    dep_id,
                    self.server.current_host_inventory(),
                    actor=principal.actor,
                    dry_run=bool(body.get("dry_run", False)),
                    queue_if_blocked=bool(body.get("queue_if_blocked", False)),
                )
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except RuntimeError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="deployment.start",
                target_id=dep_id,
                dry_run=bool(body.get("dry_run", False)),
                outcome="ok" if res.get("ok") else "conflict",
            )
            self._send_json(HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT, res)
            return

        if path.startswith("/api/v1/deployments/") and (path.endswith("/stop") or path.endswith("/drain")):
            is_drain = path.endswith("/drain")
            suffix = "/drain" if is_drain else "/stop"
            dep_id = path[len("/api/v1/deployments/") : -len(suffix)].strip("/")
            try:
                res = self.server.scheduler.stop_deployment(
                    dep_id,
                    drain=is_drain or bool(body.get("drain", True)),
                    actor=principal.actor,
                    dry_run=bool(body.get("dry_run", False)),
                )
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except RuntimeError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="deployment.drain" if is_drain else "deployment.stop",
                target_id=dep_id,
                dry_run=bool(body.get("dry_run", False)),
            )
            self._send_json(HTTPStatus.OK, res)
            return

        if path.startswith("/api/v1/deployments/") and path.endswith("/rollback"):
            dep_id = path[len("/api/v1/deployments/") : -len("/rollback")].strip("/")
            try:
                target_rev = body.get("revision")
                dep = self.server.store.rollback_deployment(
                    dep_id,
                    target_revision=int(target_rev) if target_rev is not None else None,
                    actor=principal.actor,
                )
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="deployment.rollback",
                target_id=dep_id,
                detail={"revision": dep["revision"]},
            )
            self._send_json(HTTPStatus.OK, {"deployment": dep})
            return

        if path.startswith("/api/v1/deployments/") and path.endswith("/restart"):
            dep_id = path[len("/api/v1/deployments/") : -len("/restart")].strip("/")
            try:
                res = self.server.scheduler.restart_deployment(
                    dep_id,
                    self.server.current_host_inventory(),
                    drain=bool(body.get("drain", True)),
                    actor=principal.actor,
                    dry_run=bool(body.get("dry_run", False)),
                )
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except RuntimeError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="deployment.restart",
                target_id=dep_id,
                dry_run=bool(body.get("dry_run", False)),
                outcome="ok" if res.get("ok") else "conflict",
            )
            self._send_json(HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT, res)
            return

        if path.startswith("/api/v1/deployments/") and path.endswith("/clone"):
            dep_id = path[len("/api/v1/deployments/") : -len("/clone")].strip("/")
            new_alias = str(body.get("alias") or "").strip()
            if not new_alias:
                src_dep = self.server.store.get_deployment(dep_id)
                if not src_dep:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"deployment '{dep_id}' not found"})
                    return
                new_alias = f"{src_dep['alias']}-copy"
            if bool(body.get("dry_run", False)):
                src_dep = self.server.store.get_deployment(dep_id)
                if not src_dep:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"deployment '{dep_id}' not found"})
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {"dry_run": True, "source_deployment_id": dep_id, "new_alias": new_alias},
                )
                return
            try:
                cloned = self.server.store.clone_deployment(
                    dep_id,
                    new_alias=new_alias,
                    listen_port=int(body["listen_port"]) if body.get("listen_port") is not None else None,
                    actor=principal.actor,
                )
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="deployment.clone",
                target_id=cloned["id"],
                detail={"source_id": dep_id, "alias": cloned["alias"]},
            )
            self._send_json(HTTPStatus.CREATED, {"deployment": cloned})
            return

        # Schedules
        if path == "/api/v1/schedules":
            try:
                sched = self.server.store.save_schedule(
                    schedule_id=body.get("id"),
                    deployment_id=str(body.get("deployment_id") or ""),
                    kind=str(body.get("kind") or "window"),
                    spec=body.get("spec") if isinstance(body.get("spec"), dict) else {},
                    timezone_name=str(body.get("timezone") or "UTC"),
                    missed_event_policy=str(body.get("missed_event_policy") or "skip"),
                    preemption_policy=str(body.get("preemption_policy") or "never_preempt"),
                    enabled=bool(body.get("enabled", True)),
                )
                ev = evaluate_schedule_window(sched)
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.server.scheduler.sync_sleep_state()
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="schedule.save",
                target_id=sched["id"],
                detail={"deployment_id": sched["deployment_id"], "kind": sched["kind"]},
            )
            self._send_json(HTTPStatus.CREATED, {"schedule": sched, "evaluation": ev})
            return

        if path == "/api/v1/scheduling/reconcile":
            dry_run = bool(body.get("dry_run", False))
            host = self.server.current_host_inventory()
            res = self.server.scheduler.reconcile_schedules(
                host, actor=principal.actor, dry_run=dry_run
            )
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="scheduling.reconcile",
                target_id="schedules",
                dry_run=dry_run,
                detail={"actions_count": len(res["actions"])},
            )
            self._send_json(HTTPStatus.OK, res)
            return

        # Operation cancel
        if path.startswith("/api/v1/operations/") and path.endswith("/cancel"):
            op_id = path[len("/api/v1/operations/") : -len("/cancel")].strip("/")
            op = self.server.store.get_operation(op_id)
            if not op:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"operation '{op_id}' not found"})
                return
            if op["state"] in ("succeeded", "failed", "cancelled"):
                self._send_json(HTTPStatus.OK, {"operation": op})
                return
            next_state = "cancelled" if op["state"] == "queued" else "cancelling"
            updated = self.server.store.update_operation(
                op_id, state=next_state, progress_message="Cancellation requested by operator"
            )
            self.server.scheduler.sync_sleep_state()
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="operation.cancel",
                target_id=op_id,
            )
            self._send_json(HTTPStatus.OK, {"operation": updated})
            return

        # Operation retry (re-dispatch failed/cancelled download, convert, or benchmark)
        if path.startswith("/api/v1/operations/") and path.endswith("/retry"):
            op_id = path[len("/api/v1/operations/") : -len("/retry")].strip("/")
            op = self.server.store.get_operation(op_id)
            if not op:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"operation '{op_id}' not found"})
                return
            if op["state"] not in ("failed", "cancelled"):
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"error": f"only failed or cancelled operations can be retried (current state: {op['state']})"},
                )
                return
            kind = op["kind"]
            target_id = op["target_id"]
            new_op = self.server.store.create_operation(
                kind=kind,
                target_id=target_id,
                state="queued",
                progress_message=f"Retrying {kind} on {target_id} (from {op_id})",
            )
            log_path = self.server.models.logs_root / f"{new_op['id']}.log"
            self.server.store.update_operation(new_op["id"], log_path=str(log_path))
            self.server.models._append_op_log(log_path, f"Retry requested for {op_id} ({kind} {target_id})")
            self.server.scheduler.sync_sleep_state()

            if kind == "download" and target_id:
                def _bg_retry_dl() -> None:
                    try:
                        self.server.models.download_model(
                            target_id,
                            hf_token=body.get("hf_token"),
                            dry_run=False,
                            operation_id=new_op["id"],
                        )
                    except Exception as exc:
                        cur = self.server.store.get_operation(new_op["id"])
                        if cur and cur["state"] not in ("failed", "cancelled"):
                            self.server.store.update_operation(
                                new_op["id"], state="failed", error_code="download_error", error_summary=str(exc)
                            )
                    finally:
                        self.server.scheduler.sync_sleep_state()
                threading.Thread(target=_bg_retry_dl, daemon=True).start()
            elif kind == "convert" and target_id:
                eng = str(body.get("engine") or "radiance")
                def _bg_retry_prep() -> None:
                    try:
                        self.server.models.prepare_artifact(
                            target_id, engine=eng, dry_run=False, operation_id=new_op["id"]
                        )
                    except Exception as exc:
                        cur = self.server.store.get_operation(new_op["id"])
                        if cur and cur["state"] not in ("failed", "cancelled"):
                            self.server.store.update_operation(
                                new_op["id"], state="failed", error_code="conversion_failed", error_summary=str(exc)
                            )
                    finally:
                        self.server.scheduler.sync_sleep_state()
                threading.Thread(target=_bg_retry_prep, daemon=True).start()
            elif kind == "benchmark" and target_id.count(":") >= 2:
                b_eng, b_mdl, b_prof = target_id.split(":", 2)
                def _bg_retry_bench() -> None:
                    try:
                        execute_managed_benchmark_operation(
                            store=self.server.store,
                            operation_id=new_op["id"],
                            engine=b_eng,
                            model_id=b_mdl,
                            profile_id=b_prof,
                            benchmarks_dir=self.server.config.benchmarks_dir,
                            log_fn=lambda msg: self.server.models._append_op_log(log_path, msg),
                            endpoint_url=body.get("endpoint_url"),
                            hardware_arch=str(body.get("hardware_arch") or ""),
                            system_root=self.server.config.system_root,
                        )
                    finally:
                        self.server.scheduler.sync_sleep_state()
                threading.Thread(target=_bg_retry_bench, daemon=True).start()

            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="operation.retry",
                target_id=new_op["id"],
                detail={"retried_from": op_id, "kind": kind},
            )
            self._send_json(HTTPStatus.ACCEPTED, {"operation": self.server.store.get_operation(new_op["id"]), "retried_from": op_id})
            return

        # Aimee Server service control via constrained hostctl allowlist (ADR-0007)
        if path == "/api/v1/aimee/service":
            action = str(body.get("action") or "")
            dry_run = bool(body.get("dry_run", False))
            if action not in ("start", "stop", "restart"):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "field 'action' must be one of: start, stop, restart"},
                )
                return
            unit = "smoothllm-aimee-server.service"
            if dry_run or not self.server.hostctl.is_available():
                res = {
                    "ok": True,
                    "dry_run": True,
                    "unit": unit,
                    "action": action,
                    "hostctl_available": self.server.hostctl.is_available(),
                }
            else:
                res = self.server.hostctl.call(
                    {"action": "systemctl", "subaction": action, "unit": unit, "dry_run": False}
                )
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action=f"aimee.service.{action}",
                target_id=unit,
                dry_run=dry_run,
                outcome="ok" if res.get("ok") else "failed",
            )
            self._send_json(HTTPStatus.OK if res.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR, res)
            return

        # Aimee single-use invitation enrollment via constrained hostctl (ADR-0007; never persists secret)
        if path == "/api/v1/aimee/enroll":
            mode = str(body.get("mode") or "local").strip()
            endpoint_host = str(body.get("endpoint_host") or "127.0.0.1").strip()
            endpoint_port = int(body.get("endpoint_port") or 8743)
            profile_dir = str(body.get("profile_dir") or "/var/lib/smoothllm/aimee-client").strip()
            dry_run = bool(body.get("dry_run", False))
            invitation_token = body.get("invitation_token")
            if mode not in ("local", "remote"):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "mode must be 'local' or 'remote'"})
                return
            if mode == "remote" and (not isinstance(invitation_token, str) or not invitation_token.strip()):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "remote enrollment requires a non-empty single-use invitation_token"},
                )
                return
            if dry_run or not self.server.hostctl.is_available():
                res = {
                    "ok": True,
                    "dry_run": True,
                    "mode": mode,
                    "endpoint": f"https://{endpoint_host}:{endpoint_port}",
                    "profile_dir": profile_dir,
                    "hostctl_available": self.server.hostctl.is_available(),
                }
                enr = self.server.store.get_aimee_enrollment()
            else:
                res = self.server.hostctl.call(
                    {
                        "action": "aimee_enroll",
                        "mode": mode,
                        "endpoint_host": endpoint_host,
                        "endpoint_port": endpoint_port,
                        "profile_dir": profile_dir,
                        "invitation_token": invitation_token if mode == "remote" else None,
                        "dry_run": False,
                    }
                )
                enr = self.server.store.set_aimee_enrollment(
                    {
                        "mode": mode,
                        "endpoint_host": endpoint_host,
                        "endpoint_port": endpoint_port,
                        "profile_dir": profile_dir,
                        "status": "enrolled" if res.get("ok") else "unenrolled",
                    }
                )
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="aimee.enroll",
                target_id=endpoint_host,
                dry_run=dry_run,
                outcome="ok" if res.get("ok") else "failed",
                detail={"mode": mode, "endpoint_port": endpoint_port},
            )
            self._send_json(
                HTTPStatus.OK if res.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR,
                {**res, "enrollment": enr},
            )
            return

        # Aimee enrollment (zero-secret boundary)
        if path == "/api/v1/aimee/enrollment":
            try:
                enr = self.server.store.set_aimee_enrollment(body)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="aimee.enrollment.update",
                target_id=enr["endpoint_host"],
            )
            self._send_json(HTTPStatus.OK, {"enrollment": enr})
            return

        # Managed benchmark record
        if path == "/api/v1/benchmarks/record":
            try:
                rec = self.server.store.record_benchmark(
                    engine=str(body.get("engine") or ""),
                    model_id=str(body.get("model_id") or ""),
                    metrics=body.get("metrics") if isinstance(body.get("metrics"), dict) else {},
                    deployment_id=body.get("deployment_id"),
                    hardware_arch=str(body.get("hardware_arch") or ""),
                    profile=str(body.get("profile") or ""),
                    aimee_native_enabled=bool(body.get("aimee_native_enabled", False)),
                    measured=bool(body.get("measured", True)),
                    source_file=str(body.get("source_file") or ""),
                )
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="benchmark.record",
                target_id=rec["id"],
                detail={"engine": rec["engine"], "model_id": rec["model_id"]},
            )
            self._send_json(HTTPStatus.CREATED, {"benchmark": rec})
            return

        # Managed benchmark run (persisted operation with conflict check per GUI-DESIGN §4 / M6)
        if path == "/api/v1/benchmarks/run":
            engine_name = str(body.get("engine") or "").strip()
            model_id = str(body.get("model_id") or "").strip()
            profile_id = str(body.get("profile") or "short_ctx_single").strip()
            dry_run = bool(body.get("dry_run", False))
            force = bool(body.get("force", False))
            if engine_name not in self.server.registry.engine_ids():
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": f"engine must be one of {', '.join(self.server.registry.engine_ids())}"},
                )
                return
            if not self.server.store.get_model(model_id):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"model '{model_id}' not found"})
                return
            active_deps = [
                {"id": d["id"], "alias": d["alias"], "engine": d["engine"], "device_pool": d["device_pool"]}
                for d in self.server.store.list_deployments()
                if (d.get("runtime") or {}).get("readiness") in ("starting", "ready")
            ]
            suite_candidates = [
                Path(__file__).resolve().parent.parent.parent / "bench/suites/0.5-managed-engines.json",
                Path("/usr/share/smoothllm/suites/0.5-managed-engines.json"),
            ]
            suite_profile: dict[str, Any] = {"id": profile_id}
            for sc in suite_candidates:
                if sc.is_file():
                    try:
                        sdata = json.loads(sc.read_text(encoding="utf-8"))
                        match = next((pr for pr in sdata.get("profiles", []) if pr.get("id") == profile_id), None)
                        if match:
                            suite_profile = match
                    except (OSError, ValueError):
                        pass
                    break
            if dry_run:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "dry_run": True,
                        "engine": engine_name,
                        "model_id": model_id,
                        "profile": suite_profile,
                        "active_deployment_conflicts": active_deps,
                        "requires_confirmation": len(active_deps) > 0,
                    },
                )
                return
            if active_deps and not force:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "error": "active deployments may contend with benchmark measurements; drain them or pass force=true",
                        "active_deployment_conflicts": active_deps,
                    },
                )
                return
            op = self.server.store.create_operation(
                kind="benchmark",
                target_id=f"{engine_name}:{model_id}:{profile_id}",
                state="queued",
                progress_message=f"Queued {profile_id} benchmark on {engine_name} for {model_id}",
            )
            log_path = self.server.models.logs_root / f"{op['id']}.log"
            self.server.store.update_operation(op["id"], log_path=str(log_path))
            self.server.models._append_op_log(
                log_path,
                f"Benchmark queued: engine={engine_name} model={model_id} profile={profile_id} conflicts={len(active_deps)}",
            )
            self.server.scheduler.sync_sleep_state()

            dep_id_opt = str(body.get("deployment_id") or "").strip() or None
            endpoint_opt = str(body.get("endpoint_url") or "").strip() or None
            hw_arch = str(body.get("hardware_arch") or "").strip()
            repeats_opt = int(body["repeats"]) if body.get("repeats") is not None else None
            conc_opt = int(body["concurrency"]) if body.get("concurrency") is not None else None
            max_tok_opt = int(body["max_tokens"]) if body.get("max_tokens") is not None else None
            raw_gpu_caps = body.get("gpu_power_caps")
            gpu_caps_opt: dict[str, float] | None = None
            if raw_gpu_caps is not None:
                if not isinstance(raw_gpu_caps, dict):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "field 'gpu_power_caps' must be an object mapping GPU selector to wattage"},
                    )
                    return
                try:
                    gpu_caps_opt = {str(k).strip().lower(): float(v) for k, v in raw_gpu_caps.items()}
                except (TypeError, ValueError):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "all values in 'gpu_power_caps' must be positive numbers"},
                    )
                    return
                if any(w <= 0 for w in gpu_caps_opt.values()):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "all wattages in 'gpu_power_caps' must be > 0"},
                    )
                    return

            def _apply_bench_caps(caps: dict[str, float]) -> dict[str, Any]:
                if self.server.hostctl.is_available():
                    return self.server.hostctl.call(
                        {"action": "gpu_power_cap", "subaction": "set", "caps": caps, "dry_run": False}
                    )
                return apply_gpu_power_caps(
                    caps,
                    root=self.server.config.system_root,
                    state_path=self.server.config.system_root / "run/smoothllm/gpu-power-cap-state.json",
                )

            def _restore_bench_caps() -> dict[str, Any]:
                if self.server.hostctl.is_available():
                    return self.server.hostctl.call(
                        {"action": "gpu_power_cap", "subaction": "restore", "dry_run": False}
                    )
                return restore_gpu_power_caps(
                    root=self.server.config.system_root,
                    state_path=self.server.config.system_root / "run/smoothllm/gpu-power-cap-state.json",
                )

            def _bg_bench() -> None:
                try:
                    self.server.scheduler.sync_sleep_state()
                    execute_managed_benchmark_operation(
                        store=self.server.store,
                        operation_id=op["id"],
                        engine=engine_name,
                        model_id=model_id,
                        profile_id=profile_id,
                        benchmarks_dir=self.server.config.benchmarks_dir,
                        log_fn=lambda msg: self.server.models._append_op_log(log_path, msg),
                        deployment_id=dep_id_opt,
                        endpoint_url=endpoint_opt,
                        hardware_arch=hw_arch,
                        repeats_override=repeats_opt,
                        concurrency_override=conc_opt,
                        max_tokens_override=max_tok_opt,
                        system_root=self.server.config.system_root,
                        gpu_power_caps=gpu_caps_opt,
                        apply_cap_fn=_apply_bench_caps if gpu_caps_opt else None,
                        restore_cap_fn=_restore_bench_caps if gpu_caps_opt else None,
                    )
                except Exception as exc:
                    cur = self.server.store.get_operation(op["id"])
                    if cur and cur["state"] not in ("failed", "cancelled", "succeeded"):
                        self.server.store.update_operation(
                            op["id"], state="failed", error_code="benchmark_error", error_summary=str(exc)
                        )
                finally:
                    self.server.scheduler.sync_sleep_state()

            threading.Thread(target=_bg_bench, daemon=True).start()
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="benchmark.run",
                target_id=op["id"],
                detail={"engine": engine_name, "model_id": model_id, "profile": profile_id},
            )
            self._send_json(
                HTTPStatus.ACCEPTED,
                {"operation": self.server.store.get_operation(op["id"]), "profile": suite_profile, "queued": True},
            )
            return

        # Legacy M0.2-0.4 POST endpoints (preserved intact)
        if path == "/api/v1/power/enable-wol":
            interface = body.get("interface")
            dry_run = bool(body.get("dry_run", False))
            if interface is not None and not isinstance(interface, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'interface' must be a string"})
                return
            try:
                if not dry_run and interface and self.server.hostctl.is_available():
                    result = self.server.hostctl.call(
                        {"action": "wol_enable", "interface": interface, "dry_run": False}
                    )
                    if not result.get("ok"):
                        raise RuntimeError(str(result.get("stderr") or result.get("error") or "wol_enable failed"))
                else:
                    result = enable_wol(
                        interface=interface,
                        dry_run=dry_run,
                        root=self.server.config.system_root,
                    )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except RuntimeError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="power.enable_wol",
                target_id=interface or "all",
                dry_run=dry_run,
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/v1/power/dpm":
            policy = body.get("policy")
            if not isinstance(policy, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'policy' must be a string"})
                return
            if policy != "restore" and policy not in AMD_DPM_POLICIES:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": f"unsupported policy {policy!r}; expected 'restore' or one of {sorted(AMD_DPM_POLICIES)}"},
                )
                return
            if self.server.hostctl.is_available():
                result = self.server.hostctl.call(
                    {"action": "amd_dpm", "policy": policy, "dry_run": False}
                )
            else:
                state_path = self.server.config.system_root / "run/smoothllm/amd-dpm-state.json"
                if policy == "restore":
                    result = restore_amd_dpm_state(
                        root=self.server.config.system_root,
                        state_path=state_path,
                    )
                else:
                    result = apply_amd_dpm_policy(
                        policy=policy,
                        root=self.server.config.system_root,
                        state_path=state_path,
                    )
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="power.dpm",
                target_id=policy,
                outcome="ok" if result.get("ok") else "failed",
            )
            status = HTTPStatus.OK if result.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR
            self._send_json(status, result)
            return

        if path == "/api/v1/power/gpu-cap":
            subaction = str(body.get("action") or "set").strip().lower()
            dry_run = bool(body.get("dry_run", False))
            persist = bool(body.get("persist", False))
            if subaction not in {"set", "restore"}:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": f"unsupported action {subaction!r}; expected 'set' or 'restore'"},
                )
                return
            try:
                if subaction == "set":
                    raw_caps = body.get("caps")
                    if not isinstance(raw_caps, dict) or not raw_caps:
                        raise ValueError("field 'caps' must be a non-empty object mapping GPU target to wattage")
                    caps = {str(k).strip().lower(): float(v) for k, v in raw_caps.items()}
                    if self.server.hostctl.is_available():
                        result = self.server.hostctl.call(
                            {
                                "action": "gpu_power_cap",
                                "subaction": "set",
                                "caps": caps,
                                "dry_run": dry_run,
                            }
                        )
                    else:
                        result = apply_gpu_power_caps(
                            caps,
                            root=self.server.config.system_root,
                            state_path=self.server.config.system_root / "run/smoothllm/gpu-power-cap-state.json",
                            dry_run=dry_run,
                        )
                    if persist and not dry_run and result.get("ok"):
                        cfg = PowerConfig.from_file(self.server.config.power_config_path)
                        cfg.gpu_power_caps_w.update(result.get("resolved_caps_w") or caps)
                        save_power_config(cfg, path=self.server.config.power_config_path)
                        result["persisted"] = True
                else:
                    raw_targets = body.get("targets")
                    targets = (
                        [str(t) for t in raw_targets if str(t).strip()]
                        if isinstance(raw_targets, list)
                        else None
                    )
                    use_default = bool(body.get("use_hardware_default", False))
                    if self.server.hostctl.is_available():
                        result = self.server.hostctl.call(
                            {
                                "action": "gpu_power_cap",
                                "subaction": "restore",
                                "targets": targets,
                                "use_hardware_default": use_default,
                                "dry_run": dry_run,
                            }
                        )
                    else:
                        result = restore_gpu_power_caps(
                            targets=targets,
                            use_hardware_default=use_default,
                            root=self.server.config.system_root,
                            state_path=self.server.config.system_root / "run/smoothllm/gpu-power-cap-state.json",
                            dry_run=dry_run,
                        )
                    if persist and not dry_run and result.get("ok"):
                        cfg = PowerConfig.from_file(self.server.config.power_config_path)
                        if targets:
                            for t in targets:
                                cfg.gpu_power_caps_w.pop(t.strip().lower(), None)
                            for item in result.get("restored", []):
                                cfg.gpu_power_caps_w.pop(str(item["device_id"]).lower(), None)
                        else:
                            cfg.gpu_power_caps_w = {}
                        save_power_config(cfg, path=self.server.config.power_config_path)
                        result["persisted"] = True
            except (ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except OSError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return

            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action=f"power.gpu_cap.{subaction}",
                target_id=",".join(sorted((result.get("resolved_caps_w") or {}).keys())) or "all",
                dry_run=dry_run,
                outcome="ok" if result.get("ok") else "failed",
            )
            status = HTTPStatus.OK if result.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR
            self._send_json(status, result)
            return

        if path == "/api/v1/power/config":
            dry_run = bool(body.get("dry_run", False))
            try:
                existing = PowerConfig.from_file(self.server.config.power_config_path)
                updated = PowerConfig.from_dict(body, base=existing)
                result = save_power_config(
                    updated,
                    path=self.server.config.power_config_path,
                    dry_run=dry_run,
                )
            except (ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except OSError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="power.config",
                target_id=str(self.server.config.power_config_path),
                dry_run=dry_run,
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/v1/power/sleep-daemon":
            enabled = body.get("enabled")
            dry_run = bool(body.get("dry_run", False))
            if not isinstance(enabled, bool):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'enabled' must be a boolean"})
                return
            try:
                if not dry_run and self.server.hostctl.is_available():
                    sub_en = "enable" if enabled else "disable"
                    sub_act = "start" if enabled else "stop"
                    r1 = self.server.hostctl.call(
                        {"action": "systemctl", "subaction": sub_en, "unit": "smoothllm-sleepd.service"}
                    )
                    r2 = self.server.hostctl.call(
                        {"action": "systemctl", "subaction": sub_act, "unit": "smoothllm-sleepd.service"}
                    )
                    if not (r1.get("ok") and r2.get("ok")):
                        raise RuntimeError(str(r2.get("stderr") or r1.get("stderr") or "sleepd control failed"))
                    result = {"ok": True, "enabled": enabled, "dry_run": False, "actions": [r1, r2]}
                else:
                    result = set_sleep_daemon(enabled=enabled, dry_run=dry_run)
            except RuntimeError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="power.sleep_daemon",
                target_id="smoothllm-sleepd.service",
                dry_run=dry_run,
                detail={"enabled": enabled},
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/v1/network/configure":
            interface = body.get("interface")
            mode = body.get("mode")
            dry_run = bool(body.get("dry_run", False))
            if not isinstance(interface, str) or not interface:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'interface' is required"})
                return
            if not isinstance(mode, str) or not mode:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'mode' is required"})
                return
            try:
                if not dry_run and self.server.hostctl.is_available():
                    plan = configure_interface(
                        interface=interface,
                        mode=mode,
                        address=body.get("address"),
                        gateway=body.get("gateway"),
                        dns=body.get("dns"),
                        metric=body.get("metric"),
                        dry_run=True,
                        root=self.server.config.system_root,
                        networkd_dir=self.server.config.networkd_dir,
                    )
                    filename = Path(str(plan["config_path"])).name
                    if mode == "static":
                        wres = self.server.hostctl.call(
                            {
                                "action": "network_write",
                                "filename": filename,
                                "content": str(plan["config_content"]),
                                "dry_run": False,
                            }
                        )
                    else:
                        wres = self.server.hostctl.call(
                            {
                                "action": "network_remove",
                                "filename": filename,
                                "dry_run": False,
                            }
                        )
                    if not wres.get("ok"):
                        raise RuntimeError(str(wres.get("error") or wres.get("stderr") or "network config write failed"))
                    rres = self.server.hostctl.call(
                        {"action": "network_reconfigure", "interface": interface, "dry_run": False}
                    )
                    if not rres.get("ok"):
                        raise RuntimeError(str(rres.get("stderr") or rres.get("error") or "networkctl reconfigure failed"))
                    result = {
                        **plan,
                        "dry_run": False,
                        "delegated_via_hostctl": True,
                        **({"removed": bool(wres.get("removed"))} if mode == "dhcp" else {}),
                    }
                else:
                    result = configure_interface(
                        interface=interface,
                        mode=mode,
                        address=body.get("address"),
                        gateway=body.get("gateway"),
                        dns=body.get("dns"),
                        metric=body.get("metric"),
                        dry_run=dry_run,
                        root=self.server.config.system_root,
                        networkd_dir=self.server.config.networkd_dir,
                    )
            except (ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except (RuntimeError, OSError) as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="network.configure",
                target_id=interface,
                dry_run=dry_run,
                detail={"mode": mode},
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/v1/radiance/configure":
            dry_run = bool(body.get("dry_run", False))
            restart = bool(body.get("restart", True))
            kv_cache_dtype = body.get("kv_cache_dtype", body.get("kv-cache-dtype"))
            max_num_seqs = body.get("max_num_seqs", body.get("max-num-seqs"))
            max_model_len = body.get("max_model_len", body.get("max-model-len"))
            tp = body.get("tp")
            raw_yaml = body.get("raw_yaml")
            try:
                result = configure_radiance(
                    kv_cache_dtype=kv_cache_dtype,
                    max_num_seqs=max_num_seqs,
                    max_model_len=max_model_len,
                    tp=tp,
                    raw_yaml=raw_yaml,
                    restart=restart,
                    dry_run=dry_run,
                    config_path=self.server.config.radiance_config_path,
                    binary_path=self.server.config.radiance_binary_path,
                )
            except (ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except (RuntimeError, OSError) as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="radiance.configure",
                target_id=str(self.server.config.radiance_config_path),
                dry_run=dry_run,
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/v1/radiance/service":
            action = body.get("action")
            dry_run = bool(body.get("dry_run", False))
            if not isinstance(action, str) or not action:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'action' is required"})
                return
            try:
                if not dry_run and self.server.hostctl.is_available():
                    if action not in ("start", "stop", "restart"):
                        raise ValueError("field 'action' must be one of: start, stop, restart")
                    result = self.server.hostctl.call(
                        {"action": "systemctl", "subaction": action, "unit": "radiance.service"}
                    )
                    if not result.get("ok"):
                        raise RuntimeError(str(result.get("stderr") or result.get("error") or "radiance service failed"))
                else:
                    result = control_radiance_service(action=action, dry_run=dry_run)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except RuntimeError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action=f"radiance.service.{action}",
                target_id="radiance.service",
                dry_run=dry_run,
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/v1/smoothinfer/configure":
            dry_run = bool(body.get("dry_run", False))
            restart = bool(body.get("restart", True))
            cfg_payload = {
                k: v for k, v in body.items() if k not in ("dry_run", "restart")
            }
            try:
                result = configure_smoothinfer(
                    cfg_payload,
                    restart=restart,
                    dry_run=dry_run,
                    config_path=self.server.config.smoothinfer_config_path,
                    env_path=self.server.config.smoothinfer_env_path,
                    binary_path=self.server.config.smoothinfer_binary_path,
                    backends_dir=self.server.config.smoothinfer_backends_dir,
                    therock_root=self.server.config.therock_root,
                    aimee_native_bin=self.server.config.aimee_native_bin,
                )
            except (ValueError, TypeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except (RuntimeError, OSError) as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="smoothinfer.configure",
                target_id=str(self.server.config.smoothinfer_config_path),
                dry_run=dry_run,
            )
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/v1/smoothinfer/service":
            action = body.get("action")
            dry_run = bool(body.get("dry_run", False))
            if not isinstance(action, str) or not action:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'action' is required"})
                return
            try:
                if not dry_run and self.server.hostctl.is_available():
                    if action not in ("start", "stop", "restart"):
                        raise ValueError("field 'action' must be one of: start, stop, restart")
                    if action in ("stop", "restart"):
                        self.server.hostctl.call(
                            {"action": "systemctl", "subaction": "stop", "unit": AIMEE_NATIVE_SMOOTHINFER_UNIT}
                        )
                    result = self.server.hostctl.call(
                        {"action": "systemctl", "subaction": action, "unit": SMOOTHINFER_SERVICE_UNIT}
                    )
                    if not result.get("ok"):
                        raise RuntimeError(str(result.get("stderr") or result.get("error") or "smoothinfer service failed"))
                else:
                    result = control_smoothinfer_service(action=action, dry_run=dry_run)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except RuntimeError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action=f"smoothinfer.service.{action}",
                target_id=SMOOTHINFER_SERVICE_UNIT,
                dry_run=dry_run,
            )
            self._send_json(HTTPStatus.OK, result)
            return

        # /api/v1/profiles/select
        profile_name = body.get("profile")
        dry_run = bool(body.get("dry_run", False))
        if not isinstance(profile_name, str) or not profile_name:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'profile' is required"})
            return
        try:
            if not dry_run and self.server.hostctl.is_available():
                select_profile(
                    profile_name,
                    search_dirs=self.server.config.profile_dirs,
                    dry_run=True,
                )
                result = self.server.hostctl.call(
                    {"action": "tuned_profile", "profile": profile_name, "dry_run": False}
                )
                if not result.get("ok"):
                    raise RuntimeError(str(result.get("stderr") or result.get("error") or "tuned_profile failed"))
            else:
                result = select_profile(
                    profile_name,
                    search_dirs=self.server.config.profile_dirs,
                    dry_run=dry_run,
                )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except RuntimeError as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return
        self.server.store.record_audit_event(
            actor=principal.actor,
            source="api",
            action="profile.select",
            target_id=profile_name,
            dry_run=dry_run,
        )
        self._send_json(HTTPStatus.OK, result)

    # ------------------------------------------------------------------
    # PUT & DELETE
    # ------------------------------------------------------------------

    def do_PUT(self) -> None:  # noqa: N802
        principal = self._authenticate(is_mutation=True)
        if principal is None:
            return
        path = urlparse(self.path).path.rstrip("/")
        if not path.startswith("/api/v1/deployments/"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})
            return
        if not self._require_mutations_enabled():
            return
        dep_id = path[len("/api/v1/deployments/") :].strip("/")
        existing = self.server.store.get_deployment(dep_id)
        if not existing:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"deployment '{dep_id}' not found"})
            return
        body = self._read_json_body()
        if body is None:
            return
        merged = {
            **existing.get("config", {}),
            **body,
            "deployment_id": dep_id,
            "alias": body.get("alias", existing["alias"]),
            "engine": body.get("engine", existing["engine"]),
            "model_id": body.get("model_id", existing["model_id"]),
            "device_pool": body.get("device_pool", existing["device_pool"]),
        }
        try:
            intent = DeploymentIntent.from_dict(merged)
            model_dict = self.server.store.get_model(intent.model_id)
            if not model_dict:
                raise KeyError(f"model '{intent.model_id}' not found")
            host = self.server.current_host_inventory()
            mutex_group = str(body.get("mutex_group", existing.get("mutex_group", "")) or "").strip()
            preview = self.server.scheduler.preview_deployment(
                intent, ModelRecord.from_dict(model_dict), host, mutex_group=mutex_group
            )
            if not preview["launch_spec"]["valid"]:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid deployment config", **preview})
                return
            eff_cfg = (preview["launch_spec"].get("effective_config") or {})
            saved_cfg = {
                "max_tokens_per_seq": intent.max_tokens_per_seq,
                "max_num_seqs": intent.max_num_seqs,
                "kv_cache_dtype": intent.kv_cache_dtype,
                "listen_port": intent.listen_port,
                "backend": intent.backend,
                "quantization": intent.quantization,
                "aimee_native": preview["resource_plan"]["aimee_native_policy"],
                "extra_options": intent.extra_options,
                **({"unix_socket": eff_cfg["unix_socket"]} if eff_cfg.get("unix_socket") else {}),
                **({"replica_group": eff_cfg["replica_group"]} if eff_cfg.get("replica_group") else {}),
                **({"mutex_group": mutex_group} if mutex_group else {}),
            }
            dep = self.server.store.save_deployment(
                deployment_id=dep_id,
                alias=intent.alias,
                model_id=intent.model_id,
                engine=intent.engine_id,
                config=saved_cfg,
                device_pool=list(intent.device_pool),
                rendered_spec=preview["launch_spec"],
                priority=int(body.get("priority", existing["priority"])),
                startup_policy=str(body.get("startup_policy", existing["startup_policy"])),
                wake_policy=str(body.get("wake_policy", existing["wake_policy"])),
                desired_state=existing["desired_state"],
                mutex_group=mutex_group,
                actor=principal.actor,
            )
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        self.server.store.record_audit_event(
            actor=principal.actor,
            source="api",
            action="deployment.update",
            target_id=dep_id,
            detail={"revision": dep["revision"]},
        )
        self._send_json(HTTPStatus.OK, {"deployment": dep, **preview})

    def do_DELETE(self) -> None:  # noqa: N802
        principal = self._authenticate(is_mutation=True)
        if principal is None:
            return
        path = urlparse(self.path).path.rstrip("/")
        if not self._require_mutations_enabled():
            return

        if path.startswith("/api/v1/auth/tokens/"):
            tok_id = path[len("/api/v1/auth/tokens/") :].strip("/")
            revoked = self.server.auth.revoke_api_token(tok_id)
            if not revoked:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"token '{tok_id}' not found"})
                return
            self.server.store.record_audit_event(
                actor=principal.actor, source="api", action="auth.token.revoke", target_id=tok_id
            )
            self._send_json(HTTPStatus.OK, {"revoked": True, "id": tok_id})
            return

        if path.startswith("/api/v1/models/"):
            model_id = path[len("/api/v1/models/") :].strip("/")
            try:
                res = self.server.models.delete_model(model_id)
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="model.delete",
                target_id=model_id,
            )
            self._send_json(HTTPStatus.OK, res)
            return

        if path.startswith("/api/v1/deployments/"):
            dep_id = path[len("/api/v1/deployments/") :].strip("/")
            dep = self.server.store.get_deployment(dep_id)
            if not dep:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"deployment '{dep_id}' not found"})
                return
            rt = dep.get("runtime") or {}
            if rt.get("readiness") in ("starting", "ready", "draining"):
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"error": "cannot delete active deployment; stop or drain it first"},
                )
                return
            self.server.store.delete_deployment(dep_id)
            self.server.store.record_audit_event(
                actor=principal.actor, source="api", action="deployment.delete", target_id=dep_id
            )
            self._send_json(HTTPStatus.OK, {"deleted": True, "deployment_id": dep_id})
            return

        if path.startswith("/api/v1/schedules/"):
            sched_id = path[len("/api/v1/schedules/") :].strip("/")
            if not self.server.store.delete_schedule(sched_id):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"schedule '{sched_id}' not found"})
                return
            self.server.scheduler.sync_sleep_state()
            self.server.store.record_audit_event(
                actor=principal.actor,
                source="api",
                action="schedule.delete",
                target_id=sched_id,
            )
            self._send_json(HTTPStatus.OK, {"deleted": True, "schedule_id": sched_id})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})

    def _match_mutating_post(self, path: str) -> bool:
        exact = {
            "/api/v1/profiles/select",
            "/api/v1/power/enable-wol",
            "/api/v1/power/config",
            "/api/v1/power/sleep-daemon",
            "/api/v1/power/dpm",
            "/api/v1/power/gpu-cap",
            "/api/v1/network/configure",
            "/api/v1/radiance/configure",
            "/api/v1/radiance/service",
            "/api/v1/smoothinfer/configure",
            "/api/v1/smoothinfer/service",
            "/api/v1/auth/password",
            "/api/v1/auth/tokens",
            "/api/v1/models/import",
            "/api/v1/models/download",
            "/api/v1/artifacts/reclaim",
            "/api/v1/deployments",
            "/api/v1/deployments/adopt-radiance",
            "/api/v1/schedules",
            "/api/v1/scheduling/reconcile",
            "/api/v1/aimee/enroll",
            "/api/v1/aimee/enrollment",
            "/api/v1/aimee/service",
            "/api/v1/benchmarks/record",
            "/api/v1/benchmarks/run",
        }
        if path in exact:
            return True
        if path.startswith("/api/v1/engines/") and (
            path.endswith("/install") or path.endswith("/rollback")
        ):
            return True
        if path.startswith("/api/v1/models/") and path.endswith("/prepare"):
            return True
        if path.startswith("/api/v1/deployments/") and (
            path.endswith("/start")
            or path.endswith("/stop")
            or path.endswith("/drain")
            or path.endswith("/restart")
            or path.endswith("/clone")
            or path.endswith("/rollback")
        ):
            return True
        if path.startswith("/api/v1/operations/") and (path.endswith("/cancel") or path.endswith("/retry")):
            return True
        return False


def create_server(config: AdminConfig) -> SmoothLLMAdminServer:
    return SmoothLLMAdminServer(config)
