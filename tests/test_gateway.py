"""Tests for the dedicated OpenAI-compatible streaming gateway (ADR-0001 / INFERENCE-PLATFORM §2)."""

from __future__ import annotations

import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from smoothllm.auth import AuthManager
from smoothllm.gateway import GatewayConfig, create_gateway_server
from smoothllm.state import StateStore


class _MockUpstreamServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, *, fail_closed_503: bool = False, stream_delay_s: float = 0.0) -> None:
        self.fail_closed_503 = fail_closed_503
        self.stream_delay_s = stream_delay_s
        self.seen_headers: list[dict[str, str]] = []
        self.seen_bodies: list[dict[str, Any]] = []
        self.client_disconnected = threading.Event()
        super().__init__(("127.0.0.1", 0), _MockUpstreamHandler)


class _MockUpstreamHandler(BaseHTTPRequestHandler):
    server: _MockUpstreamServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(n)
        body = json.loads(raw.decode("utf-8"))
        self.server.seen_headers.append({k.lower(): v for k, v in self.headers.items()})
        self.server.seen_bodies.append(body)

        if self.server.fail_closed_503:
            payload = json.dumps({"error": "Aimee authority unreachable (fail-closed)"}).encode("utf-8")
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for tok in ("hello", " ", "world"):
                    chunk = f'data: {{"choices":[{{"delta":{{"content":"{tok}"}}}}]}}\n\n'.encode("utf-8")
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    if self.server.stream_delay_s > 0:
                        time.sleep(self.server.stream_delay_s)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.server.client_disconnected.set()
            return

        if self.server.stream_delay_s > 0:
            time.sleep(self.server.stream_delay_s)
        payload = json.dumps(
            {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "model": body.get("model"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10},
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class TestManagedGateway(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "state.db"
        self.store = StateStore(self.db_path)
        self.auth = AuthManager(self.store)
        self.raw_token, _ = self.auth.create_api_token("gateway-client")

        self.store.upsert_model(
            {
                "id": "mdl-qwen4",
                "name": "Qwen4 35B A3B",
                "source_uri": "file:///models/qwen4.rad",
                "architecture": "qwen4exp",
                "aimee_native_adapter_id": "qwen4-35b-a3b",
                "local_path": "/models/qwen4.rad",
                "size_bytes": 1024,
            }
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _start_server(self, srv: ThreadingHTTPServer) -> threading.Thread:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return t

    def test_auth_models_streaming_and_aimee_header_forwarding(self) -> None:
        upstream = _MockUpstreamServer()
        self._start_server(upstream)
        bridge_port = upstream.server_address[1]
        self.store.save_deployment(
            deployment_id="dep-qwen4",
            alias="primary-qwen4",
            model_id="mdl-qwen4",
            engine="radiance",
            config={
                "listen_port": 18081,
                "aimee_native": {"enabled": True, "listen_port": bridge_port},
            },
            device_pool=["0000:c3:00.0"],
        )
        self.store.update_deployment_runtime("dep-qwen4", readiness="ready")

        gw = create_gateway_server(GatewayConfig(port=0, state_db_path=self.db_path))
        self._start_server(gw)
        gw_port = gw.server_address[1]
        try:
            # 1. /health unauthenticated
            c = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
            c.request("GET", "/health")
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            health = json.loads(r.read().decode("utf-8"))
            self.assertEqual(health["service"], "smoothllm-gateway")
            self.assertEqual(health["route_count"], 1)
            c.close()

            # 2. /v1/models fails closed without Bearer token
            c = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
            c.request("GET", "/v1/models")
            r = c.getresponse()
            self.assertEqual(r.status, 401)
            r.read()
            c.close()

            # 3. /v1/models lists managed deployment alias with Bearer token
            c = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
            c.request("GET", "/v1/models", headers={"Authorization": f"Bearer {self.raw_token}"})
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            models = json.loads(r.read().decode("utf-8"))
            self.assertEqual(models["data"][0]["id"], "primary-qwen4")
            self.assertTrue(models["data"][0]["smoothllm"]["aimee_native_enabled"])
            c.close()

            # 4. Streaming chat completions relays SSE chunks + all 5 X-Aimee-* context headers
            c = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
            payload = json.dumps(
                {
                    "model": "primary-qwen4",
                    "stream": True,
                    "messages": [{"role": "user", "content": "hi"}],
                }
            )
            c.request(
                "POST",
                "/v1/chat/completions",
                body=payload,
                headers={
                    "Authorization": f"Bearer {self.raw_token}",
                    "Content-Type": "application/json",
                    "X-Aimee-Persona": "engineer",
                    "X-Aimee-Role": "operator",
                    "X-Aimee-Project": "smoothllm",
                    "X-Aimee-Workspace": "main",
                    "X-Aimee-Cwd": "/home/virant/dev/smoothllm",
                },
            )
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            self.assertIn("text/event-stream", r.getheader("Content-Type") or "")
            self.assertEqual(r.getheader("X-SmoothLLM-Aimee-Native"), "true")
            stream_text = r.read().decode("utf-8")
            self.assertIn("hello", stream_text)
            self.assertIn("[DONE]", stream_text)
            c.close()

            hdrs = upstream.seen_headers[-1]
            self.assertEqual(hdrs.get("x-aimee-persona"), "engineer")
            self.assertEqual(hdrs.get("x-aimee-role"), "operator")
            self.assertEqual(hdrs.get("x-aimee-project"), "smoothllm")
            self.assertEqual(hdrs.get("x-aimee-workspace"), "main")
            self.assertEqual(hdrs.get("x-aimee-cwd"), "/home/virant/dev/smoothllm")
        finally:
            gw.shutdown()
            gw.server_close()
            upstream.shutdown()
            upstream.server_close()

    def test_fail_closed_503_and_backpressure_429(self) -> None:
        # Fail-closed 503 passthrough
        fc_upstream = _MockUpstreamServer(fail_closed_503=True)
        self._start_server(fc_upstream)
        self.store.save_deployment(
            deployment_id="dep-fc",
            alias="fc-alias",
            model_id="mdl-qwen4",
            engine="radiance",
            config={
                "listen_port": 18082,
                "aimee_native": {"enabled": True, "listen_port": fc_upstream.server_address[1]},
            },
            device_pool=["0000:c3:00.0"],
        )

        # Slow upstream for backpressure 429 test
        slow_upstream = _MockUpstreamServer(stream_delay_s=0.35)
        self._start_server(slow_upstream)
        self.store.save_deployment(
            deployment_id="dep-slow",
            alias="slow-alias",
            model_id="mdl-qwen4",
            engine="llamacpp",
            config={"listen_port": slow_upstream.server_address[1], "aimee_native": {"enabled": False}},
            device_pool=["0000:c3:00.0"],
        )

        gw = create_gateway_server(
            GatewayConfig(
                port=0,
                state_db_path=self.db_path,
                max_concurrent=1,
                max_queue=0,
                queue_timeout_s=0.5,
            )
        )
        self._start_server(gw)
        gw_port = gw.server_address[1]
        try:
            # Verify 503 passthrough
            c = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
            c.request(
                "POST",
                "/v1/chat/completions",
                body=json.dumps({"model": "fc-alias", "messages": [{"role": "user", "content": "hi"}]}),
                headers={"Authorization": f"Bearer {self.raw_token}", "Content-Type": "application/json"},
            )
            r = c.getresponse()
            self.assertEqual(r.status, 503)
            self.assertIn("fail-closed", r.read().decode("utf-8"))
            c.close()

            # Verify 429 backpressure when max_concurrent=1 and max_queue=0
            statuses: list[int] = []
            def _hit() -> None:
                conn = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
                conn.request(
                    "POST",
                    "/v1/chat/completions",
                    body=json.dumps({"model": "slow-alias", "messages": [{"role": "user", "content": "hi"}]}),
                    headers={"Authorization": f"Bearer {self.raw_token}", "Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                resp.read()
                statuses.append(resp.status)
                conn.close()

            t1 = threading.Thread(target=_hit)
            t1.start()
            time.sleep(0.08)
            _hit()
            t1.join(timeout=5)
            self.assertIn(200, statuses)
            self.assertIn(429, statuses)
        finally:
            gw.shutdown()
            gw.server_close()
            fc_upstream.shutdown()
            fc_upstream.server_close()
            slow_upstream.shutdown()
            slow_upstream.server_close()


if __name__ == "__main__":
    unittest.main()
