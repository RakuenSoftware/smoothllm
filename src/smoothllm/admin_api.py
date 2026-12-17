"""Local-only HTTP administration service for SmoothLLM (Milestone 0.2).

Scope strictly follows docs/ARCHITECTURE.md:
- Read-only hardware and driver diagnostics
- Packaged TuneD profile listing and optional selection
- Kernel and runtime tuple status & rollback inspection
- Exported benchmark manifest listing

Never starts, stops, or configures inference applications.
"""

from __future__ import annotations

import hmac
import json
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from smoothllm import __version__
from smoothllm.apt_check import inspect_apt_config
from smoothllm.gate import evaluate_qualification_gate
from smoothllm.inventory import discover_inventory
from smoothllm.manifest import build_runtime_manifest
from smoothllm.network import DEFAULT_NETWORKD_DIR, configure_interface, inspect_network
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
)
from smoothllm.recommend import recommend_tuples
from smoothllm.rollback import (
    DEFAULT_SNAPSHOT_DIR,
    build_rollback_plan,
    inspect_rollback_status,
    load_last_known_good,
)
from smoothllm.system import collect_sleep_eligibility_report, collect_system_report
from smoothllm.topology import probe_topology
from smoothllm.tuples import load_tuple, verify_system_against_tuple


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
    system_root: Path = Path("/")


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
        model_name = model_field if isinstance(model_field, str) else (
            model_field.get("name") if isinstance(model_field, dict) else None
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


class SmoothLLMAdminServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, config: AdminConfig):
        self.config = config
        super().__init__((config.host, config.port), _AdminRequestHandler)


class _AdminRequestHandler(BaseHTTPRequestHandler):
    server: SmoothLLMAdminServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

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

    def _check_auth(self) -> bool:
        expected = self.server.config.auth_token
        if not expected:
            return True
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "missing bearer token"})
            return False
        provided = auth[len("Bearer ") :]
        if not hmac.compare_digest(provided, expected):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "invalid bearer token"})
            return False
        return True

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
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
                },
            )
            return

        if not self._check_auth():
            return

        if path == "/api/v1/diagnostics":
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
                    "amd_dpm_state": read_amd_dpm_state(root=self.server.config.system_root),
                    "amd_dpm_policies": sorted(AMD_DPM_POLICIES),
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
                {"benchmarks": _list_benchmarks(self.server.config.benchmarks_dir)},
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

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._check_auth():
            return

        path = urlparse(self.path).path.rstrip("/")
        post_endpoints = {
            "/api/v1/profiles/select",
            "/api/v1/power/enable-wol",
            "/api/v1/power/config",
            "/api/v1/power/sleep-daemon",
            "/api/v1/power/dpm",
            "/api/v1/network/configure",
            "/api/v1/radiance/configure",
            "/api/v1/radiance/service",
        }
        if path not in post_endpoints:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown endpoint: {path}"})
            return

        if not self.server.config.allow_mutations:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "mutation disabled (start smoothllm-admin with --allow-mutations)"},
            )
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON request body"})
            return

        if not isinstance(body, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "JSON request body must be an object"})
            return

        if path == "/api/v1/power/enable-wol":
            interface = body.get("interface")
            dry_run = bool(body.get("dry_run", False))
            if interface is not None and not isinstance(interface, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'interface' must be a string"})
                return
            try:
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
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/v1/power/dpm":
            policy = body.get("policy")
            if not isinstance(policy, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'policy' must be a string"})
                return
            state_path = self.server.config.system_root / "run/smoothllm-amd-dpm-state.json"
            if policy == "restore":
                result = restore_amd_dpm_state(
                    root=self.server.config.system_root,
                    state_path=state_path,
                )
            elif policy in AMD_DPM_POLICIES:
                result = apply_amd_dpm_policy(
                    policy=policy,
                    root=self.server.config.system_root,
                    state_path=state_path,
                )
            else:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": f"unsupported policy {policy!r}; expected 'restore' or one of {sorted(AMD_DPM_POLICIES)}"},
                )
                return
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
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/v1/power/sleep-daemon":
            enabled = body.get("enabled")
            dry_run = bool(body.get("dry_run", False))
            if not isinstance(enabled, bool):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'enabled' must be a boolean"})
                return
            try:
                result = set_sleep_daemon(enabled=enabled, dry_run=dry_run)
            except RuntimeError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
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
            self._send_json(HTTPStatus.OK, result)
            return

        if path == "/api/v1/radiance/service":
            action = body.get("action")
            dry_run = bool(body.get("dry_run", False))
            if not isinstance(action, str) or not action:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'action' is required"})
                return
            try:
                result = control_radiance_service(action=action, dry_run=dry_run)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            except RuntimeError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, result)
            return

        profile_name = body.get("profile")
        dry_run = bool(body.get("dry_run", False))
        if not isinstance(profile_name, str) or not profile_name:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'profile' is required"})
            return

        try:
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

        self._send_json(HTTPStatus.OK, result)


def create_server(config: AdminConfig) -> SmoothLLMAdminServer:
    return SmoothLLMAdminServer(config)
