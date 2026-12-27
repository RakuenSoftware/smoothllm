"""Headless management CLI client (smoothllm-ctl) for smoothllm-admin (ADR-0001 / INFERENCE-PLATFORM §3).

Provides full CLI parity with SmoothGUI over loopback HTTP using stdlib only:
- health, engines, models (list|import|discover|download|prepare),
- deployments (list|start|stop|drain|restart|rollback|logs),
- schedules (list|reconcile), operations (list|logs|cancel|retry),
- aimee (status), gateway (routes), recommend.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from smoothllm import __version__

DEFAULT_ADMIN_URL = "http://127.0.0.1:8420"


def _api_call(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    token: str | None = None,
    timeout_s: float = 30.0,
) -> tuple[int, dict[str, Any]]:
    url = base_url.rstrip("/") + path
    headers: dict[str, str] = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            payload = json.loads(raw) if raw.strip() else {"error": str(exc)}
            return exc.code, payload
        finally:
            exc.close()


def _emit(status: int, payload: dict[str, Any]) -> int:
    print(json.dumps(payload, indent=2))
    return 0 if 200 <= status < 300 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoothllm-ctl",
        description="Headless CLI client for SmoothLLM managed inference API (smoothllm-admin).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--url",
        default=os.environ.get("SMOOTHLLM_ADMIN_URL", DEFAULT_ADMIN_URL),
        help=f"smoothllm-admin base URL (default: {DEFAULT_ADMIN_URL})",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("SMOOTHLLM_ADMIN_TOKEN"),
        help="Bearer API token (or set SMOOTHLLM_ADMIN_TOKEN)",
    )

    sub = parser.add_subparsers(dest="group", required=True)

    sub.add_parser("health", help="Query daemon health")
    sub.add_parser("engines", help="List installed engines and capability tiers")

    # models
    p_m = sub.add_parser("models", help="Manage model library")
    ms = p_m.add_subparsers(dest="action", required=True)
    ms.add_parser("list", help="List registered models")
    p_md = ms.add_parser("discover", help="Search Hugging Face Hub for models")
    p_md.add_argument("query", help="Search query")
    p_md.add_argument("--limit", type=int, default=12)
    p_mi = ms.add_parser("import", help="Import local model file/directory")
    p_mi.add_argument("local_path")
    p_mi.add_argument("--name", default="")
    p_mdl = ms.add_parser("download", help="Download a model URI (hf:// or https://)")
    p_mdl.add_argument("source_uri")
    p_mdl.add_argument("--name", default="")
    p_mdl.add_argument("--dry-run", action="store_true")
    p_mdl.add_argument("--async", dest="run_async", action="store_true")
    p_mp = ms.add_parser("prepare", help="Prepare derived engine artifact (RAD)")
    p_mp.add_argument("model_id")
    p_mp.add_argument("--engine", choices=("smoothinfer", "radiance", "llamacpp"), default="smoothinfer")
    p_mp.add_argument("--dry-run", action="store_true")
    p_mp.add_argument("--async", dest="run_async", action="store_true")

    # deployments
    p_d = sub.add_parser("deployments", help="Manage inference deployments")
    ds = p_d.add_subparsers(dest="action", required=True)
    ds.add_parser("list", help="List deployments and active reservations")
    for act in ("start", "stop", "drain", "restart", "rollback"):
        pa = ds.add_parser(act, help=f"{act.capitalize()} a deployment")
        pa.add_argument("deployment_id")
        pa.add_argument("--dry-run", action="store_true")
        if act == "start":
            pa.add_argument("--queue-if-blocked", action="store_true")
    p_dl = ds.add_parser("logs", help="Fetch redacted systemd logs for a deployment")
    p_dl.add_argument("deployment_id")
    p_dl.add_argument("--lines", type=int, default=100)

    # schedules
    p_s = sub.add_parser("schedules", help="Manage deployment schedules")
    ss = p_s.add_subparsers(dest="action", required=True)
    ss.add_parser("list", help="List schedules and live window evaluations")
    p_sr = ss.add_parser("reconcile", help="Run schedule and priority-queue reconciliation")
    p_sr.add_argument("--dry-run", action="store_true")

    # operations
    p_o = sub.add_parser("operations", help="Inspect and control durable operations")
    osub = p_o.add_subparsers(dest="action", required=True)
    p_ol = osub.add_parser("list", help="List operations")
    p_ol.add_argument("--active", action="store_true")
    p_olog = osub.add_parser("logs", help="Inspect operation logs")
    p_olog.add_argument("operation_id")
    p_oc = osub.add_parser("cancel", help="Cancel a queued or running operation")
    p_oc.add_argument("operation_id")
    p_or = osub.add_parser("retry", help="Retry a failed or cancelled operation")
    p_or.add_argument("operation_id")

    # aimee
    p_a = sub.add_parser("aimee", help="Inspect Aimee and aimee-native status")
    asub = p_a.add_subparsers(dest="action", required=True)
    asub.add_parser("status", help="Show local Aimee Server, CLI, mTLS enrollment, and active bridges")

    # gateway
    p_g = sub.add_parser("gateway", help="Inspect managed OpenAI gateway routes")
    gsub = p_g.add_subparsers(dest="action", required=True)
    gsub.add_parser("routes", help="List managed alias and direct loopback routes")

    # smoothinfer
    p_si = sub.add_parser("smoothinfer", help="First-class Smoothinfer heterogeneous inference control")
    sisub = p_si.add_subparsers(dest="action", required=True)
    sisub.add_parser("status", help="Inspect Smoothinfer binary, plugins, live models, 3-slot banks, and service state")
    p_sid = sisub.add_parser("devices", help="Probe Smoothinfer heterogeneous GPU/NPU/CPU topology")
    p_sid.add_argument("--reprobe", action="store_true")
    p_sis = sisub.add_parser("service", help="Control smoothinfer.service (drains aimee-native-smoothinfer first)")
    p_sis.add_argument("svc_action", choices=("start", "stop", "restart", "enable", "disable"))
    p_sis.add_argument("--dry-run", action="store_true")

    # radiance
    p_rad = sub.add_parser("radiance", help="smooth-radiance maintenance helpers")
    rsub = p_rad.add_subparsers(dest="action", required=True)
    p_rt = rsub.add_parser("tune", help="Build or refresh smooth-radiance rad-tune kernel DB")
    p_rt.add_argument("--arch", default="", help="Target AMD arch (e.g. gfx1100; auto-detected if omitted)")
    p_rt.add_argument("--dry-run", action="store_true")

    # recommend
    p_r = sub.add_parser("recommend", help="Benchmark-driven engine recommendation for a model")
    p_r.add_argument("model_id")
    p_r.add_argument(
        "--preference",
        choices=("throughput", "latency", "efficiency", "long_context"),
        default="throughput",
    )
    p_r.add_argument("--override-engine", default="")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    base = args.url
    tok = args.token

    try:
        if args.group == "health":
            return _emit(*_api_call(base, "/api/v1/health", token=tok))
        if args.group == "engines":
            return _emit(*_api_call(base, "/api/v1/engines", token=tok))
        if args.group == "models":
            if args.action == "list":
                return _emit(*_api_call(base, "/api/v1/models", token=tok))
            if args.action == "discover":
                qs = urllib.parse.urlencode({"q": args.query, "limit": str(args.limit)})
                return _emit(*_api_call(base, f"/api/v1/models/discover?{qs}", token=tok))
            if args.action == "import":
                body = {"local_path": args.local_path}
                if args.name:
                    body["name"] = args.name
                return _emit(*_api_call(base, "/api/v1/models/import", method="POST", body=body, token=tok))
            if args.action == "download":
                body = {"source_uri": args.source_uri, "dry_run": args.dry_run, "async": args.run_async}
                if args.name:
                    body["name"] = args.name
                return _emit(*_api_call(base, "/api/v1/models/download", method="POST", body=body, token=tok))
            if args.action == "prepare":
                body = {"engine": args.engine, "dry_run": args.dry_run, "async": args.run_async}
                return _emit(
                    *_api_call(
                        base,
                        f"/api/v1/models/{urllib.parse.quote(args.model_id, safe='')}/prepare",
                        method="POST",
                        body=body,
                        token=tok,
                    )
                )
        if args.group == "deployments":
            if args.action == "list":
                return _emit(*_api_call(base, "/api/v1/deployments", token=tok))
            dep_q = urllib.parse.quote(args.deployment_id, safe="")
            if args.action == "logs":
                return _emit(*_api_call(base, f"/api/v1/deployments/{dep_q}/logs?lines={int(args.lines)}", token=tok))
            body = {"dry_run": bool(getattr(args, "dry_run", False))}
            if args.action == "start" and getattr(args, "queue_if_blocked", False):
                body["queue_if_blocked"] = True
            return _emit(*_api_call(base, f"/api/v1/deployments/{dep_q}/{args.action}", method="POST", body=body, token=tok))
        if args.group == "schedules":
            if args.action == "list":
                return _emit(*_api_call(base, "/api/v1/schedules", token=tok))
            return _emit(
                *_api_call(
                    base,
                    "/api/v1/scheduling/reconcile",
                    method="POST",
                    body={"dry_run": args.dry_run},
                    token=tok,
                )
            )
        if args.group == "operations":
            if args.action == "list":
                qs = "?active=1" if args.active else ""
                return _emit(*_api_call(base, f"/api/v1/operations{qs}", token=tok))
            op_q = urllib.parse.quote(args.operation_id, safe="")
            if args.action == "logs":
                return _emit(*_api_call(base, f"/api/v1/operations/{op_q}/logs", token=tok))
            return _emit(*_api_call(base, f"/api/v1/operations/{op_q}/{args.action}", method="POST", body={}, token=tok))
        if args.group == "aimee":
            return _emit(*_api_call(base, "/api/v1/aimee", token=tok))
        if args.group == "gateway":
            return _emit(*_api_call(base, "/api/v1/gateway/routes", token=tok))
        if args.group == "smoothinfer":
            if args.action == "status":
                return _emit(*_api_call(base, "/api/v1/smoothinfer", token=tok))
            if args.action == "devices":
                qs = "?reprobe=1" if args.reprobe else ""
                return _emit(*_api_call(base, f"/api/v1/smoothinfer/devices{qs}", token=tok))
            if args.action == "service":
                return _emit(
                    *_api_call(
                        base,
                        "/api/v1/smoothinfer/service",
                        method="POST",
                        body={"action": args.svc_action, "dry_run": bool(args.dry_run)},
                        token=tok,
                    )
                )
        if args.group == "radiance":
            body_rt: dict[str, Any] = {"dry_run": bool(args.dry_run)}
            if args.arch:
                body_rt["arch"] = args.arch
            return _emit(
                *_api_call(base, "/api/v1/engines/radiance/tune", method="POST", body=body_rt, token=tok, timeout_s=610.0)
            )
        if args.group == "recommend":
            body: dict[str, Any] = {"model_id": args.model_id, "preference": args.preference}
            if args.override_engine:
                body["manual_override_engine"] = args.override_engine
            return _emit(*_api_call(base, "/api/v1/recommendations/engine", method="POST", body=body, token=tok))
    except (OSError, urllib.error.URLError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
