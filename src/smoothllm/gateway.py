"""Dedicated OpenAI-compatible managed inference gateway (ADR-0001 / INFERENCE-PLATFORM §2).

Runs outside smoothllm-admin's HTTP server thread pool so per-token streaming never
contends with management operations. Features:
- Stable model alias routing across managed llama.cpp, Radiance, and Strata deployments
- Automatic routing through bound aimee-native bridges when enabled (preserving fail-closed 503)
- Bearer API token verification against SQLite api_tokens (hashed, revocable, zero secret logs)
- Unbuffered SSE/chunked streaming pass-through with immediate client-disconnect cancellation
- Bounded concurrency & queue backpressure with observable 429/503 error responses
- Forwarding of X-Aimee-{Persona,Role,Project,Workspace,Cwd} context headers
"""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from smoothllm import __version__
from smoothllm.auth import AuthManager
from smoothllm.state import DEFAULT_STATE_DB_PATH, StateStore

DEFAULT_GATEWAY_HOST = "127.0.0.1"
DEFAULT_GATEWAY_PORT = 8421
DEFAULT_MAX_CONCURRENT = 32
DEFAULT_MAX_QUEUE = 64
DEFAULT_QUEUE_TIMEOUT_S = 15.0
DEFAULT_UPSTREAM_TIMEOUT_S = 300.0
DEFAULT_MAX_BODY_BYTES = 16 * 1024 * 1024

_AIMEE_FORWARD_HEADERS = (
    "X-Aimee-Persona",
    "X-Aimee-Role",
    "X-Aimee-Project",
    "X-Aimee-Workspace",
    "X-Aimee-Cwd",
)
_SAFE_HEADER_RE = re.compile(r"[\r\n\x00]")


def _sanitize_header_value(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = _SAFE_HEADER_RE.sub("", value).strip()
    return cleaned[:256] if cleaned else None


@dataclass
class GatewayConfig:
    host: str = DEFAULT_GATEWAY_HOST
    port: int = DEFAULT_GATEWAY_PORT
    state_db_path: Path = DEFAULT_STATE_DB_PATH
    auth_token: str | None = None
    allow_unauthenticated: bool = False
    max_concurrent: int = DEFAULT_MAX_CONCURRENT
    max_queue: int = DEFAULT_MAX_QUEUE
    queue_timeout_s: float = DEFAULT_QUEUE_TIMEOUT_S
    upstream_timeout_s: float = DEFAULT_UPSTREAM_TIMEOUT_S
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES


def resolve_deployment_route(dep: dict[str, Any]) -> dict[str, Any]:
    """Compute direct and managed (aimee-native-aware) loopback target for a deployment."""
    cfg = dep.get("config") if isinstance(dep.get("config"), dict) else {}
    rt = dep.get("runtime") if isinstance(dep.get("runtime"), dict) else {}
    port = int(cfg.get("listen_port") or 8081)
    an_cfg = cfg.get("aimee_native") if isinstance(cfg.get("aimee_native"), dict) else {}
    an_enabled = bool(an_cfg.get("enabled"))
    an_port = int(an_cfg.get("listen_port") or (port + 100))
    target_port = an_port if an_enabled else port
    return {
        "deployment_id": str(dep["id"]),
        "alias": str(dep["alias"]),
        "engine": str(dep["engine"]),
        "readiness": str(rt.get("readiness") or "stopped"),
        "aimee_native_enabled": an_enabled,
        "direct_port": port,
        "target_port": target_port,
        "direct_endpoint": f"http://127.0.0.1:{port}/v1",
        "managed_endpoint": f"http://127.0.0.1:{target_port}/v1",
    }


class _BackpressureGate:
    """Bounded concurrency semaphore + bounded waiting queue for observable backpressure."""

    def __init__(self, max_concurrent: int, max_queue: int, queue_timeout_s: float) -> None:
        self.max_concurrent = max(1, int(max_concurrent))
        self.max_queue = max(0, int(max_queue))
        self.queue_timeout_s = max(0.05, float(queue_timeout_s))
        self._cond = threading.Condition()
        self._in_flight = 0
        self._queued = 0

    def stats(self) -> dict[str, int]:
        with self._cond:
            return {
                "in_flight": self._in_flight,
                "queued": self._queued,
                "max_concurrent": self.max_concurrent,
                "max_queue": self.max_queue,
            }

    def acquire(self) -> tuple[bool, str]:
        """Try to acquire an execution slot; returns (acquired, reason)."""
        deadline = time.monotonic() + self.queue_timeout_s
        with self._cond:
            if self._in_flight < self.max_concurrent:
                self._in_flight += 1
                return True, "ok"
            if self._queued >= self.max_queue:
                return False, "queue_full"
            self._queued += 1
            try:
                while self._in_flight >= self.max_concurrent:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False, "queue_timeout"
                    self._cond.wait(timeout=remaining)
                self._in_flight += 1
                return True, "ok"
            finally:
                self._queued -= 1

    def release(self) -> None:
        with self._cond:
            self._in_flight = max(0, self._in_flight - 1)
            self._cond.notify()


class SmoothLLMGatewayServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, config: GatewayConfig) -> None:
        self.config = config
        self.store = StateStore(Path(config.state_db_path))
        self.auth = AuthManager(self.store, static_bearer_token=config.auth_token)
        self.gate = _BackpressureGate(
            max_concurrent=config.max_concurrent,
            max_queue=config.max_queue,
            queue_timeout_s=config.queue_timeout_s,
        )
        super().__init__((config.host, config.port), _GatewayRequestHandler)

    def list_routes(self) -> list[dict[str, Any]]:
        return [resolve_deployment_route(d) for d in self.store.list_deployments()]

    def find_route(self, model_name: str | None) -> dict[str, Any] | None:
        routes = self.list_routes()
        if model_name:
            for r in routes:
                if r["alias"] == model_name or r["deployment_id"] == model_name:
                    return r
            return None
        ready = [r for r in routes if r["readiness"] == "ready"]
        if len(ready) == 1:
            return ready[0]
        if len(routes) == 1:
            return routes[0]
        return None


class _GatewayRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: SmoothLLMGatewayServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _send_json(
        self,
        status: int | HTTPStatus,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def _send_openai_error(
        self,
        status: int | HTTPStatus,
        message: str,
        *,
        error_type: str = "invalid_request_error",
        code: str = "gateway_error",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self._send_json(
            status,
            {"error": {"message": message, "type": error_type, "code": code}},
            extra_headers=extra_headers,
        )

    def _check_auth(self) -> bool:
        if self.server.config.allow_unauthenticated:
            return True
        auth_header = self.headers.get("Authorization")
        if auth_header:
            principal, status, _err = self.server.auth.authenticate_request(
                authorization_header=auth_header,
                cookie_header=None,
                csrf_header=None,
                is_mutation=False,
            )
            if principal is not None and status == 200:
                return True
        self._send_openai_error(
            HTTPStatus.UNAUTHORIZED,
            "Missing or invalid Bearer API token",
            error_type="authentication_error",
            code="unauthorized",
            extra_headers={"WWW-Authenticate": "Bearer"},
        )
        return False

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/health":
            routes = self.server.list_routes()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "smoothllm-gateway",
                    "version": __version__,
                    "route_count": len(routes),
                    "backpressure": self.server.gate.stats(),
                },
            )
            return

        if not self._check_auth():
            return

        if path == "/v1/models":
            routes = self.server.list_routes()
            data = [
                {
                    "id": r["alias"],
                    "object": "model",
                    "owned_by": f"smoothllm:{r['engine']}",
                    "smoothllm": {
                        "deployment_id": r["deployment_id"],
                        "engine": r["engine"],
                        "readiness": r["readiness"],
                        "aimee_native_enabled": r["aimee_native_enabled"],
                    },
                }
                for r in routes
            ]
            self._send_json(HTTPStatus.OK, {"object": "list", "data": data})
            return

        self._send_openai_error(HTTPStatus.NOT_FOUND, f"Unknown gateway endpoint: {path}", code="not_found")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path not in ("/v1/chat/completions", "/v1/completions", "/v1/embeddings"):
            self._send_openai_error(HTTPStatus.NOT_FOUND, f"Unknown gateway endpoint: {path}", code="not_found")
            return

        if not self._check_auth():
            return

        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_openai_error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length header")
            return
        if length <= 0 or length > self.server.config.max_body_bytes:
            self._send_openai_error(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE if length > self.server.config.max_body_bytes else HTTPStatus.BAD_REQUEST,
                f"Request body must be between 1 and {self.server.config.max_body_bytes} bytes",
            )
            return

        raw_body = self.rfile.read(length)
        try:
            parsed_body = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send_openai_error(HTTPStatus.BAD_REQUEST, "Request body must be valid UTF-8 JSON")
            return
        if not isinstance(parsed_body, dict):
            self._send_openai_error(HTTPStatus.BAD_REQUEST, "Request body must be a JSON object")
            return

        model_name = parsed_body.get("model")
        route = self.server.find_route(str(model_name) if model_name is not None else None)
        if route is None:
            available = [r["alias"] for r in self.server.list_routes()]
            self._send_openai_error(
                HTTPStatus.NOT_FOUND,
                f"Managed model alias {model_name!r} not found (available: {', '.join(available) or 'none'})",
                code="model_not_found",
            )
            return

        acquired, reason = self.server.gate.acquire()
        if not acquired:
            if reason == "queue_full":
                self._send_openai_error(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    "Gateway concurrency queue is full; retry after backoff",
                    error_type="rate_limit_error",
                    code="gateway_backpressure",
                    extra_headers={"Retry-After": "1"},
                )
            else:
                self._send_openai_error(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    "Timed out waiting for gateway concurrency slot",
                    error_type="server_error",
                    code="gateway_queue_timeout",
                    extra_headers={"Retry-After": "1"},
                )
            return

        conn: http.client.HTTPConnection | None = None
        try:
            fwd_headers: dict[str, str] = {
                "Content-Type": self.headers.get("Content-Type") or "application/json",
                "Accept": self.headers.get("Accept") or "*/*",
                "Content-Length": str(len(raw_body)),
                "Connection": "close",
            }
            for hdr_name in _AIMEE_FORWARD_HEADERS:
                val = _sanitize_header_value(self.headers.get(hdr_name))
                if val is not None:
                    fwd_headers[hdr_name] = val

            conn = http.client.HTTPConnection(
                "127.0.0.1",
                int(route["target_port"]),
                timeout=self.server.config.upstream_timeout_s,
            )
            target_path = path + (f"?{parsed.query}" if parsed.query else "")
            conn.request("POST", target_path, body=raw_body, headers=fwd_headers)
            resp = conn.getresponse()

            content_type = resp.getheader("Content-Type") or "application/json"
            content_length = resp.getheader("Content-Length")
            is_streaming = (
                bool(parsed_body.get("stream"))
                or "text/event-stream" in content_type.lower()
                or content_length is None
            )

            self.send_response(resp.status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("X-SmoothLLM-Deployment", route["deployment_id"])
            self.send_header("X-SmoothLLM-Aimee-Native", "true" if route["aimee_native_enabled"] else "false")

            if is_streaming:
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                while True:
                    chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(4096)
                    if not chunk:
                        break
                    size_line = f"{len(chunk):x}\r\n".encode("ascii")
                    self.wfile.write(size_line + chunk + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            else:
                body = resp.read()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # Client cancelled stream; immediately close upstream socket to stop generation
            self.close_connection = True
        except (OSError, http.client.HTTPException) as exc:
            self._send_openai_error(
                HTTPStatus.SERVICE_UNAVAILABLE,
                f"Upstream deployment '{route['alias']}' unreachable: {exc}",
                error_type="server_error",
                code="upstream_unavailable",
            )
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
            self.server.gate.release()


def create_gateway_server(config: GatewayConfig) -> SmoothLLMGatewayServer:
    return SmoothLLMGatewayServer(config)
