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
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from smoothllm import __version__
from smoothllm.apt_check import inspect_apt_config
from smoothllm.cleanup import (
    clean_engine_artifacts,
    prune_model_junk,
    remove_model,
    scan_storage_summary,
)
from smoothllm.gate import evaluate_qualification_gate
from smoothllm.manifest import build_runtime_manifest
from smoothllm.power import (
    DEFAULT_POWER_CONFIG_PATH,
    PowerConfig,
    enable_wol,
    evaluate_sleep_eligibility,
    probe_power_status,
)
from smoothllm.profiles import DEFAULT_PROFILE_DIRS, get_active_profile, list_profiles, select_profile
from smoothllm.recommend import recommend_tuples
from smoothllm.rollback import (
    DEFAULT_SNAPSHOT_DIR,
    build_rollback_plan,
    inspect_rollback_status,
    load_last_known_good,
)
from smoothllm.system import collect_system_report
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
        items.append(
            {
                "file": path.name,
                "timestamp_utc": data.get("timestamp_utc"),
                "host_idle": data.get("host_idle"),
                "kernel": data.get("system", {}).get("kernel", {}).get("release"),
                "model_sha256": data.get("model", {}).get("sha256"),
                "result_count": len(data.get("results", [])),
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
            ".json": "application/json; charset=utf-8",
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

        if path == "/api/v1/apt":
            self._send_json(HTTPStatus.OK, inspect_apt_config())
            return

        if path == "/api/v1/power":
            pstatus = probe_power_status()
            report = collect_system_report()
            cfg = PowerConfig.from_file(DEFAULT_POWER_CONFIG_PATH)
            elig = evaluate_sleep_eligibility(cfg, report, pstatus)
            self._send_json(HTTPStatus.OK, {**pstatus, "sleep_eligibility": elig})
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

        if path == "/api/v1/storage":
            qs = parse_qs(urlparse(self.path).query)
            extra_dirs = [Path(d) for d in qs.get("dir", []) if d.strip()]
            self._send_json(HTTPStatus.OK, scan_storage_summary(extra_dirs=extra_dirs or None))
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
        if path not in ("/api/v1/profiles/select", "/api/v1/power/enable-wol", "/api/v1/storage/clean"):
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

        if path == "/api/v1/storage/clean":
            action = body.get("action")
            dry_run = bool(body.get("dry_run", True))
            apply = not dry_run
            raw_dirs = body.get("extra_dirs")
            if raw_dirs is not None and (not isinstance(raw_dirs, list) or not all(isinstance(d, str) for d in raw_dirs)):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'extra_dirs' must be a list of strings"})
                return
            extra_dirs = [Path(d) for d in (raw_dirs or []) if d.strip()] or None
            if action == "prune":
                result = prune_model_junk(extra_dirs=extra_dirs, apply=apply)
                self._send_json(HTTPStatus.OK, result)
                return
            if action == "clean_engines":
                engines = body.get("engines")
                if engines is not None and (not isinstance(engines, list) or not all(isinstance(e, str) for e in engines)):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'engines' must be a list of strings"})
                    return
                categories = body.get("categories")
                if categories is not None and (not isinstance(categories, list) or not all(isinstance(c, str) for c in categories)):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'categories' must be a list of strings"})
                    return
                force = bool(body.get("force", False))
                result = clean_engine_artifacts(
                    engines=engines or ["all"],
                    categories=categories,
                    apply=apply,
                    force=force,
                )
                self._send_json(HTTPStatus.OK, result)
                return
            if action == "remove_model":
                query = body.get("query")
                if not isinstance(query, str) or not query.strip():
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'query' is required for remove_model"})
                    return
                result = remove_model(query.strip(), extra_dirs=extra_dirs, apply=apply)
                status = HTTPStatus.OK if result["status"] in ("removed", "dry_run") else HTTPStatus.BAD_REQUEST
                self._send_json(status, result)
                return
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "field 'action' must be one of: prune, clean_engines, remove_model"},
            )
            return

        if path == "/api/v1/power/enable-wol":
            interface = body.get("interface")
            dry_run = bool(body.get("dry_run", False))
            if interface is not None and not isinstance(interface, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'interface' must be a string"})
                return
            try:
                result = enable_wol(interface=interface, dry_run=dry_run)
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
