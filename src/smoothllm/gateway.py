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

import hashlib
import http.client
import json
import re
import socket
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from smoothllm import __version__
from smoothllm.aimee import default_aimee_native_port
from smoothllm.auth import AuthManager
from smoothllm.state import DEFAULT_STATE_DB_PATH, StateStore

DEFAULT_GATEWAY_HOST = "127.0.0.1"
DEFAULT_GATEWAY_PORT = 8421
DEFAULT_MAX_CONCURRENT = 32
DEFAULT_MAX_QUEUE = 64
DEFAULT_QUEUE_TIMEOUT_S = 15.0
DEFAULT_UPSTREAM_TIMEOUT_S = 900.0
DEFAULT_MAX_BODY_BYTES = 64 * 1024 * 1024
DEFAULT_ROUTE_CACHE_TTL_S = 1.5
DEFAULT_LISTEN_BACKLOG = 128
FAST_JSON_SCAN_THRESHOLD_BYTES = 65536
REPLICA_AFFINITY_MAX_LOAD_SKEW = 1

_MODEL_FIELD_RE = re.compile(rb'"model"\s*:\s*"([^"\\]{1,256})"')
_STREAM_FIELD_RE = re.compile(rb'"stream"\s*:\s*(true|false)')
_PREFIX_FIELD_RE = re.compile(rb'"(?:messages|prompt)"\s*:\s*')


def _extract_affinity_key(headers: Any, raw_body: bytes) -> str | None:
    """Compute a lightweight session/prefix affinity key for KV-cache-friendly replica routing."""
    session_hdr = _sanitize_header_value(headers.get("X-SmoothLLM-Session"))
    if session_hdr:
        return f"sess:{session_hdr}"
    ws = _sanitize_header_value(headers.get("X-Aimee-Workspace"))
    proj = _sanitize_header_value(headers.get("X-Aimee-Project"))
    if ws or proj:
        return f"aimee:{ws or ''}:{proj or ''}"
    # Fast byte-slice prefix scan without full JSON parsing (keeps large contexts zero-copy)
    head = raw_body[:4096]
    m = _PREFIX_FIELD_RE.search(head)
    if m is not None:
        snippet = head[m.end() : m.end() + 512]
        if snippet:
            return f"pfx:{hashlib.blake2b(snippet, digest_size=8).hexdigest()}"
    return None


def _extract_route_fields(raw_body: bytes) -> tuple[str | None, bool, bool]:
    """Extract (model, stream, valid_object) with a fast-path for large prompt payloads.

    Avoids full json.loads() + GIL contention on 64 KiB - 16 MiB long-context requests
    when top-level routing fields are trivially extractable.
    """
    stripped = raw_body.strip()
    if not stripped or not stripped.startswith(b"{") or not stripped.endswith(b"}"):
        return None, False, False
    if len(stripped) > FAST_JSON_SCAN_THRESHOLD_BYTES:
        # Check head and tail (8 KiB each) where OpenAI clients place "model" and "stream"
        probe = stripped[:8192] + b"\n" + stripped[-8192:]
        m_model = _MODEL_FIELD_RE.search(probe)
        m_stream = _STREAM_FIELD_RE.search(probe)
        if m_model is not None:
            model = m_model.group(1).decode("utf-8", errors="replace")
            stream = bool(m_stream and m_stream.group(1) == b"true")
            return model, stream, True
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, False, False
    if not isinstance(parsed, dict):
        return None, False, False
    model_val = parsed.get("model")
    return (str(model_val) if model_val is not None else None), bool(parsed.get("stream")), True


class _NoDelayHTTPConnection(http.client.HTTPConnection):
    """Loopback HTTPConnection with TCP_NODELAY enabled immediately on connect."""

    def connect(self) -> None:
        super().connect()
        if self.sock is not None:
            try:
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass


class _UnixHTTPConnection(http.client.HTTPConnection):
    """Zero-TCP-overhead AF_UNIX HTTP/1.1 connection for local Smoothinfer IPC."""

    def __init__(self, socket_path: str, timeout: float = DEFAULT_UPSTREAM_TIMEOUT_S) -> None:
        super().__init__("localhost", port=80, timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


class _UpstreamPool:
    """Thread-safe loopback HTTP/1.1 keep-alive pool supporting TCP ports and Unix sockets."""

    def __init__(self, *, max_idle_per_port: int = 16, timeout_s: float = DEFAULT_UPSTREAM_TIMEOUT_S) -> None:
        self._max_idle = max(1, int(max_idle_per_port))
        self._timeout_s = float(timeout_s)
        self._lock = threading.Lock()
        self._idle: dict[int | str, deque[http.client.HTTPConnection]] = defaultdict(deque)

    def _new_conn(self, target: int | str) -> http.client.HTTPConnection:
        if isinstance(target, str):
            return _UnixHTTPConnection(target, timeout=self._timeout_s)
        return _NoDelayHTTPConnection("127.0.0.1", target, timeout=self._timeout_s)

    def acquire(self, target: int | str) -> tuple[http.client.HTTPConnection, bool]:
        """Return (conn, from_pool) for either a loopback TCP port or AF_UNIX socket path."""
        with self._lock:
            bucket = self._idle.get(target)
            while bucket:
                conn = bucket.pop()
                if conn.sock is not None:
                    return conn, True
        return self._new_conn(target), False

    def release(self, target: int | str, conn: http.client.HTTPConnection) -> None:
        if conn.sock is None:
            return
        with self._lock:
            bucket = self._idle[target]
            if len(bucket) < self._max_idle:
                bucket.append(conn)
                return
        try:
            conn.close()
        except OSError:
            pass

    def close_all(self) -> None:
        with self._lock:
            buckets = list(self._idle.values())
            self._idle.clear()
        for bucket in buckets:
            for conn in bucket:
                try:
                    conn.close()
                except OSError:
                    pass

_AIMEE_FORWARD_HEADERS = (
    "X-Aimee-Persona",
    "X-Aimee-Role",
    "X-Aimee-Project",
    "X-Aimee-Workspace",
    "X-Aimee-Cwd",
    "X-Aimee-Session",
    "X-SmoothLLM-Session",
    "X-Aimee-Ingest",
    "X-SmoothLLM-Skip-Ingest",
    "X-Aimee-Internal",
    "Anthropic-Version",
    "Anthropic-Beta",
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
    route_cache_ttl_s: float = DEFAULT_ROUTE_CACHE_TTL_S


def resolve_deployment_route(dep: dict[str, Any]) -> dict[str, Any]:
    """Compute direct and managed (aimee-native-aware) loopback target for a deployment."""
    cfg = dep.get("config") if isinstance(dep.get("config"), dict) else {}
    rt = dep.get("runtime") if isinstance(dep.get("runtime"), dict) else {}
    port = int(cfg.get("listen_port") or 8000)
    an_cfg = cfg.get("aimee_native") if isinstance(cfg.get("aimee_native"), dict) else {}
    an_enabled = bool(an_cfg.get("enabled"))
    an_port = int(an_cfg.get("listen_port") or default_aimee_native_port(port))
    target_port = an_port if an_enabled else port
    extra_opts = cfg.get("extra_options") if isinstance(cfg.get("extra_options"), dict) else {}
    rendered = dep.get("rendered_spec") if isinstance(dep.get("rendered_spec"), dict) else {}
    eff_cfg = rendered.get("effective_config") if isinstance(rendered.get("effective_config"), dict) else {}
    raw_uds = cfg.get("unix_socket") or extra_opts.get("unix_socket") or eff_cfg.get("unix_socket")
    target_uds = (
        str(raw_uds).strip()
        if (not an_enabled and isinstance(raw_uds, str) and raw_uds.strip())
        else ""
    )
    replica_group = str(
        cfg.get("replica_group") or extra_opts.get("replica_group") or eff_cfg.get("replica_group") or ""
    ).strip()
    return {
        "deployment_id": str(dep["id"]),
        "alias": str(dep["alias"]),
        "replica_group": replica_group,
        "engine": str(dep["engine"]),
        "readiness": str(rt.get("readiness") or "stopped"),
        "aimee_native_enabled": an_enabled,
        "direct_port": port,
        "target_port": target_port,
        "target_unix_socket": target_uds,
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
    request_queue_size = DEFAULT_LISTEN_BACKLOG

    def __init__(self, config: GatewayConfig) -> None:
        self.config = config
        self.store = StateStore(Path(config.state_db_path))
        self.auth = AuthManager(self.store, static_bearer_token=config.auth_token)
        self.gate = _BackpressureGate(
            max_concurrent=config.max_concurrent,
            max_queue=config.max_queue,
            queue_timeout_s=config.queue_timeout_s,
        )
        self.upstream_pool = _UpstreamPool(timeout_s=config.upstream_timeout_s)
        self._route_lock = threading.Lock()
        self._route_cache: list[dict[str, Any]] | None = None
        self._route_cache_at: float = 0.0
        self._dep_load_lock = threading.Lock()
        self._dep_in_flight: dict[str, int] = defaultdict(int)
        self._rr_counter = 0
        super().__init__((config.host, config.port), _GatewayRequestHandler)

    def acquire_deployment(self, deployment_id: str) -> None:
        with self._dep_load_lock:
            self._dep_in_flight[deployment_id] += 1

    def release_deployment(self, deployment_id: str) -> None:
        with self._dep_load_lock:
            cur = self._dep_in_flight.get(deployment_id, 0)
            if cur <= 1:
                self._dep_in_flight.pop(deployment_id, None)
            else:
                self._dep_in_flight[deployment_id] = cur - 1

    def server_close(self) -> None:
        self.upstream_pool.close_all()
        super().server_close()

    def invalidate_route_cache(self) -> None:
        with self._route_lock:
            self._route_cache = None
            self._route_cache_at = 0.0

    def list_routes(self, *, bypass_cache: bool = False) -> list[dict[str, Any]]:
        ttl = max(0.0, float(self.config.route_cache_ttl_s))
        now = time.monotonic()
        if not bypass_cache and ttl > 0.0:
            with self._route_lock:
                if self._route_cache is not None and (now - self._route_cache_at) < ttl:
                    return list(self._route_cache)
        routes = [resolve_deployment_route(d) for d in self.store.list_deployments()]
        if ttl > 0.0:
            with self._route_lock:
                self._route_cache = list(routes)
                self._route_cache_at = now
        return routes

    def select_route(
        self,
        model_name: str | None,
        *,
        affinity_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Select a direct route or a prefix-sticky/least-loaded member of a replica_group."""
        routes = self.list_routes()
        if model_name:
            for r in routes:
                if r["alias"] == model_name or r["deployment_id"] == model_name:
                    return r
            pool = [r for r in routes if r.get("replica_group") == model_name]
            if not pool:
                return None
            ready_pool = [r for r in pool if r["readiness"] == "ready"]
            candidates = sorted(ready_pool or pool, key=lambda item: item["deployment_id"])
            if len(candidates) == 1:
                return candidates[0]
            with self._dep_load_lock:
                loads = [self._dep_in_flight.get(c["deployment_id"], 0) for c in candidates]
                min_load = min(loads)
                if affinity_key:
                    digest = hashlib.blake2b(affinity_key.encode("utf-8"), digest_size=8).digest()
                    pref_idx = int.from_bytes(digest, "big") % len(candidates)
                    if loads[pref_idx] <= min_load + REPLICA_AFFINITY_MAX_LOAD_SKEW:
                        return candidates[pref_idx]
                least_indices = [i for i, ld in enumerate(loads) if ld == min_load]
                chosen_idx = least_indices[self._rr_counter % len(least_indices)]
                self._rr_counter += 1
                return candidates[chosen_idx]
        ready = [r for r in routes if r["readiness"] == "ready"]
        if len(ready) == 1:
            return ready[0]
        if len(routes) == 1:
            return routes[0]
        return None

    def find_route(self, model_name: str | None) -> dict[str, Any] | None:
        return self.select_route(model_name)


class _GatewayRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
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
            seen_ids: set[str] = set()
            data = []
            groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for r in routes:
                seen_ids.add(r["alias"])
                if r.get("replica_group"):
                    groups[r["replica_group"]].append(r)
                data.append(
                    {
                        "id": r["alias"],
                        "object": "model",
                        "owned_by": f"smoothllm:{r['engine']}",
                        "smoothllm": {
                            "deployment_id": r["deployment_id"],
                            "engine": r["engine"],
                            "readiness": r["readiness"],
                            "aimee_native_enabled": r["aimee_native_enabled"],
                            "replica_group": r.get("replica_group") or None,
                        },
                    }
                )
            for grp_name, members in sorted(groups.items()):
                if grp_name in seen_ids:
                    continue
                ready_count = sum(1 for m in members if m["readiness"] == "ready")
                data.append(
                    {
                        "id": grp_name,
                        "object": "model",
                        "owned_by": f"smoothllm:replica_group:{members[0]['engine']}",
                        "smoothllm": {
                            "replica_group": grp_name,
                            "replicas": [m["deployment_id"] for m in members],
                            "ready_replicas": ready_count,
                            "readiness": "ready" if ready_count > 0 else "stopped",
                        },
                    }
                )
            self._send_json(HTTPStatus.OK, {"object": "list", "data": data})
            return

        self._send_openai_error(HTTPStatus.NOT_FOUND, f"Unknown gateway endpoint: {path}", code="not_found")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path not in ("/v1/chat/completions", "/v1/completions", "/v1/embeddings", "/v1/messages"):
            self._send_openai_error(HTTPStatus.NOT_FOUND, f"Unknown gateway endpoint: {path}", code="not_found")
            return

        if not self._check_auth():
            return

        te = (self.headers.get("Transfer-Encoding") or "").lower()
        max_bytes = self.server.config.max_body_bytes
        if "chunked" in te:
            chunks: list[bytes] = []
            total = 0
            try:
                while True:
                    size_line = self.rfile.readline(64)
                    if not size_line:
                        self._send_openai_error(HTTPStatus.BAD_REQUEST, "Truncated chunked request body")
                        return
                    chunk_size = int(size_line.split(b";", 1)[0].strip(), 16)
                    if chunk_size < 0:
                        raise ValueError("negative chunk size")
                    if chunk_size == 0:
                        # Consume trailing headers / CRLF
                        while True:
                            trailer = self.rfile.readline(1024)
                            if not trailer or trailer in (b"\r\n", b"\n"):
                                break
                        break
                    total += chunk_size
                    if total > max_bytes:
                        self._send_openai_error(
                            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                            f"Request body exceeds limit of {max_bytes} bytes",
                        )
                        return
                    data = self.rfile.read(chunk_size)
                    if len(data) != chunk_size:
                        self._send_openai_error(HTTPStatus.BAD_REQUEST, "Truncated chunk payload")
                        return
                    chunks.append(data)
                    crlf = self.rfile.read(2)
                    if crlf != b"\r\n":
                        self._send_openai_error(HTTPStatus.BAD_REQUEST, "Malformed chunk terminator")
                        return
            except ValueError:
                self._send_openai_error(HTTPStatus.BAD_REQUEST, "Invalid chunked encoding size")
                return
            raw_body = b"".join(chunks)
            if not raw_body:
                self._send_openai_error(HTTPStatus.BAD_REQUEST, "Request body must not be empty")
                return
        else:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send_openai_error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length header")
                return
            if length <= 0 or length > max_bytes:
                self._send_openai_error(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE if length > max_bytes else HTTPStatus.BAD_REQUEST,
                    f"Request body must be between 1 and {max_bytes} bytes",
                )
                return
            raw_body = self.rfile.read(length)
        model_name, req_stream, valid_obj = _extract_route_fields(raw_body)
        if not valid_obj:
            self._send_openai_error(HTTPStatus.BAD_REQUEST, "Request body must be a valid UTF-8 JSON object")
            return

        affinity_key = _extract_affinity_key(self.headers, raw_body)
        route = self.server.select_route(model_name, affinity_key=affinity_key)
        if route is None:
            # Refresh route cache once on miss in case a deployment was just added
            self.server.invalidate_route_cache()
            route = self.server.select_route(model_name, affinity_key=affinity_key)
        if route is None:
            routes = self.server.list_routes()
            available = sorted(
                {r["alias"] for r in routes} | {r["replica_group"] for r in routes if r.get("replica_group")}
            )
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
        target_uds = str(route.get("target_unix_socket") or "").strip()
        target_key: int | str = (
            target_uds if (target_uds and Path(target_uds).is_socket()) else int(route["target_port"])
        )
        dep_id = str(route["deployment_id"])
        reusable = False
        self.server.acquire_deployment(dep_id)
        try:
            fwd_headers: dict[str, str] = {
                "Content-Type": self.headers.get("Content-Type") or "application/json",
                "Accept": self.headers.get("Accept") or "*/*",
                "Content-Length": str(len(raw_body)),
                "Connection": "keep-alive",
            }
            for hdr_name in _AIMEE_FORWARD_HEADERS:
                val = _sanitize_header_value(self.headers.get(hdr_name))
                if val is not None:
                    fwd_headers[hdr_name] = val

            target_path = path + (f"?{parsed.query}" if parsed.query else "")
            conn, from_pool = self.server.upstream_pool.acquire(target_key)
            try:
                conn.request("POST", target_path, body=raw_body, headers=fwd_headers)
                resp = conn.getresponse()
            except (http.client.HTTPException, OSError):
                if not from_pool:
                    raise
                try:
                    conn.close()
                except OSError:
                    pass
                conn = self.server.upstream_pool._new_conn(target_key)
                conn.request("POST", target_path, body=raw_body, headers=fwd_headers)
                resp = conn.getresponse()

            content_type = resp.getheader("Content-Type") or "application/json"
            content_length = resp.getheader("Content-Length")
            resp_conn_hdr = (resp.getheader("Connection") or "").lower()
            client_wants_close = (
                (self.headers.get("Connection") or "").lower() == "close"
                or self.request_version == "HTTP/1.0"
            )
            is_streaming = (
                req_stream
                or "text/event-stream" in content_type.lower()
                or content_length is None
            )

            self.send_response(resp.status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("X-SmoothLLM-Deployment", dep_id)
            self.send_header("X-SmoothLLM-Aimee-Native", "true" if route["aimee_native_enabled"] else "false")
            if route.get("replica_group"):
                self.send_header("X-SmoothLLM-Replica-Group", str(route["replica_group"]))

            if is_streaming:
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close" if client_wants_close else "keep-alive")
                self.end_headers()
                self.close_connection = client_wants_close
                while True:
                    chunk = resp.read1(16384) if hasattr(resp, "read1") else resp.read(8192)
                    if not chunk:
                        break
                    size_line = f"{len(chunk):x}\r\n".encode("ascii")
                    self.wfile.write(size_line + chunk + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
                reusable = resp_conn_hdr != "close" and not resp.will_close
            else:
                body = resp.read()
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close" if client_wants_close else "keep-alive")
                self.end_headers()
                self.close_connection = client_wants_close
                self.wfile.write(body)
                self.wfile.flush()
                reusable = resp_conn_hdr != "close" and not resp.will_close
        except (BrokenPipeError, ConnectionResetError):
            # Client cancelled stream; immediately close upstream socket to stop generation
            self.close_connection = True
            reusable = False
        except (OSError, http.client.HTTPException) as exc:
            self.close_connection = True
            reusable = False
            self._send_openai_error(
                HTTPStatus.SERVICE_UNAVAILABLE,
                f"Upstream deployment '{route['alias']}' unreachable: {exc}",
                error_type="server_error",
                code="upstream_unavailable",
            )
        finally:
            if conn is not None:
                if reusable:
                    self.server.upstream_pool.release(target_key, conn)
                else:
                    try:
                        conn.close()
                    except OSError:
                        pass
            self.server.release_deployment(dep_id)
            self.server.gate.release()


def create_gateway_server(config: GatewayConfig) -> SmoothLLMGatewayServer:
    return SmoothLLMGatewayServer(config)
