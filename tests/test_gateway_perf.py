"""Unit tests for smoothllm-gateway streaming hot-path optimizations."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from smoothllm.auth import AuthManager
from smoothllm.gateway import (
    DEFAULT_LISTEN_BACKLOG,
    FAST_JSON_SCAN_THRESHOLD_BYTES,
    GatewayConfig,
    SmoothLLMGatewayServer,
    _GatewayRequestHandler,
    _extract_route_fields,
    create_gateway_server,
)
from smoothllm.state import StateStore


class _ReplicaUpstream(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, name: str, delay_s: float = 0.0) -> None:
        self.name = name
        self.delay_s = delay_s
        self.hits = 0
        self._hit_lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _ReplicaHandler)


class _ReplicaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _ReplicaUpstream  # type: ignore[assignment]

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(n)
        with self.server._hit_lock:
            self.server.hits += 1
        if self.server.delay_s > 0:
            time.sleep(self.server.delay_s)
        is_stream = b'"stream":true' in raw or b'"stream": true' in raw
        if is_stream:
            c1 = f'data: {{"replica":"{self.server.name}"}}\n\n'.encode("utf-8")
            c2 = b"data: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(f"{len(c1):x}\r\n".encode("ascii") + c1 + b"\r\n")
            self.wfile.write(f"{len(c2):x}\r\n".encode("ascii") + c2 + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return
        body = json.dumps({"replica": self.server.name}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()


class TestGatewayPerfOptimizations(unittest.TestCase):
    def test_disable_nagle_algorithm_and_listen_backlog(self) -> None:
        self.assertTrue(_GatewayRequestHandler.disable_nagle_algorithm)
        self.assertGreaterEqual(SmoothLLMGatewayServer.request_queue_size, 128)
        self.assertEqual(SmoothLLMGatewayServer.request_queue_size, DEFAULT_LISTEN_BACKLOG)

    def test_extract_route_fields_small_payload(self) -> None:
        raw = json.dumps({"model": "nemochonk-nano-95b", "stream": True, "messages": []}).encode("utf-8")
        model, stream, valid = _extract_route_fields(raw)
        self.assertTrue(valid)
        self.assertEqual(model, "nemochonk-nano-95b")
        self.assertTrue(stream)

    def test_extract_route_fields_large_payload_fast_path(self) -> None:
        padding = "x" * (FAST_JSON_SCAN_THRESHOLD_BYTES + 4096)
        raw = (
            '{"model":"nemochonk-nano-95b","messages":[{"role":"user","content":"'
            + padding
            + '"}],"stream":true}'
        ).encode("utf-8")
        self.assertGreater(len(raw), FAST_JSON_SCAN_THRESHOLD_BYTES)
        model, stream, valid = _extract_route_fields(raw)
        self.assertTrue(valid)
        self.assertEqual(model, "nemochonk-nano-95b")
        self.assertTrue(stream)

    def test_extract_route_fields_rejects_non_object(self) -> None:
        _, _, valid = _extract_route_fields(b"[1, 2, 3]")
        self.assertFalse(valid)
        _, _, valid2 = _extract_route_fields(b"not-json")
        self.assertFalse(valid2)

    def test_api_token_cache_and_instant_cross_instance_revocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.db"
            admin_auth = AuthManager(StateStore(db))
            gw_auth = AuthManager(StateStore(db), api_token_cache_ttl_s=30.0, last_used_debounce_s=60.0)
            raw_tok, meta = admin_auth.create_api_token("perf-client")
            hdr = f"Bearer {raw_tok}"

            # First auth populates cache
            p1, s1, _ = gw_auth.authenticate_request(
                authorization_header=hdr, cookie_header=None, csrf_header=None, is_mutation=False
            )
            self.assertEqual(s1, 200)
            self.assertEqual(p1.actor, "token:perf-client")
            # Second auth hits in-memory cache without SQLite write
            p2, s2, _ = gw_auth.authenticate_request(
                authorization_header=hdr, cookie_header=None, csrf_header=None, is_mutation=False
            )
            self.assertEqual(s2, 200)
            self.assertEqual(p2.actor, "token:perf-client")

            # Revoke via a SEPARATE AuthManager (simulating smoothllm-admin vs smoothllm-gateway)
            self.assertTrue(admin_auth.revoke_api_token(meta["id"]))
            p3, s3, _ = gw_auth.authenticate_request(
                authorization_header=hdr, cookie_header=None, csrf_header=None, is_mutation=False
            )
            self.assertIsNone(p3)
            self.assertEqual(s3, 403)

    def test_streaming_keepalive_reuse_and_prefix_sticky_replica_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.db"
            store = StateStore(db)
            auth = AuthManager(store)
            raw_tok, _ = auth.create_api_token("pool-client")
            store.upsert_model({"id": "mdl-small", "name": "Small 1.5B"})

            up0 = _ReplicaUpstream("gpu0")
            up1 = _ReplicaUpstream("gpu1")
            threading.Thread(target=up0.serve_forever, daemon=True).start()
            threading.Thread(target=up1.serve_forever, daemon=True).start()
            store.save_deployment(
                deployment_id="dep-gpu0",
                alias="small-gpu0",
                model_id="mdl-small",
                engine="llamacpp",
                config={"listen_port": up0.server_address[1], "replica_group": "small-pool"},
                device_pool=["0000:03:00.0"],
            )
            store.update_deployment_runtime("dep-gpu0", readiness="ready")
            store.save_deployment(
                deployment_id="dep-gpu1",
                alias="small-gpu1",
                model_id="mdl-small",
                engine="llamacpp",
                config={"listen_port": up1.server_address[1], "replica_group": "small-pool"},
                device_pool=["0000:23:00.0"],
            )
            store.update_deployment_runtime("dep-gpu1", readiness="ready")

            gw = create_gateway_server(GatewayConfig(port=0, state_db_path=db))
            threading.Thread(target=gw.serve_forever, daemon=True).start()
            gw_port = gw.server_address[1]
            try:
                # 1. /v1/models lists pooled alias
                c = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
                c.request("GET", "/v1/models", headers={"Authorization": f"Bearer {raw_tok}"})
                r = c.getresponse()
                models = json.loads(r.read().decode("utf-8"))
                ids = {m["id"] for m in models["data"]}
                self.assertIn("small-pool", ids)

                # 2. Streaming SSE preserves HTTP/1.1 keep-alive across consecutive requests
                c.connect() if c.sock is None else None
                sock_before = id(c.sock)
                seen_deployments: list[str] = []
                payload = json.dumps(
                    {
                        "model": "small-pool",
                        "stream": True,
                        "messages": [{"role": "system", "content": "shared-long-prefix-abc"}],
                    }
                ).encode("utf-8")
                for _ in range(3):
                    c.request(
                        "POST",
                        "/v1/chat/completions",
                        body=payload,
                        headers={
                            "Authorization": f"Bearer {raw_tok}",
                            "Content-Type": "application/json",
                            "Connection": "keep-alive",
                        },
                    )
                    resp = c.getresponse()
                    self.assertEqual(resp.status, 200)
                    self.assertFalse(resp.will_close)
                    self.assertEqual(resp.getheader("X-SmoothLLM-Replica-Group"), "small-pool")
                    seen_deployments.append(resp.getheader("X-SmoothLLM-Deployment") or "")
                    text = resp.read().decode("utf-8")
                    self.assertIn("[DONE]", text)
                self.assertEqual(id(c.sock), sock_before)
                # Identical prompt prefix must stick to the same replica for KV reuse
                self.assertEqual(len(set(seen_deployments)), 1)
                preferred = seen_deployments[0]

                # 3. Under load skew (>=2 in-flight on preferred), spillover hits the idle replica
                gw.acquire_deployment(preferred)
                gw.acquire_deployment(preferred)
                try:
                    spilled = gw.select_route("small-pool", affinity_key="sess:test-spill")
                    self.assertIsNotNone(spilled)
                    # Force the preferred key directly to prove spillover
                    other = "dep-gpu1" if preferred == "dep-gpu0" else "dep-gpu0"
                    c.request(
                        "POST",
                        "/v1/chat/completions",
                        body=payload,
                        headers={
                            "Authorization": f"Bearer {raw_tok}",
                            "Content-Type": "application/json",
                        },
                    )
                    resp2 = c.getresponse()
                    self.assertEqual(resp2.status, 200)
                    self.assertEqual(resp2.getheader("X-SmoothLLM-Deployment"), other)
                    resp2.read()
                finally:
                    gw.release_deployment(preferred)
                    gw.release_deployment(preferred)
                c.close()
            finally:
                gw.shutdown()
                gw.server_close()
                up0.shutdown()
                up0.server_close()
                up1.shutdown()
                up1.server_close()


if __name__ == "__main__":
    unittest.main()
