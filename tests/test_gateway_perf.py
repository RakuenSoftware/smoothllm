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



    def test_unix_socket_upstream_pool_and_anthropic_messages_route(self) -> None:
        import socketserver
        from http.server import BaseHTTPRequestHandler
        from smoothllm.gateway import resolve_deployment_route

        conn_count = 0
        req_count = 0
        seen_paths: list[str] = []

        class _UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

            def process_request(self, request, client_address):  # type: ignore[override]
                nonlocal conn_count
                conn_count += 1
                super().process_request(request, client_address)

        class _UnixHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                nonlocal req_count
                req_count += 1
                seen_paths.append(self.path)
                n = int(self.headers.get("Content-Length") or "0")
                _ = self.rfile.read(n)
                body = (
                    b'data: {"type":"content_block_delta","delta":{"text":"uds-ok"}}\n\n'
                    b"data: [DONE]\n\n"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            uds_path = t / "si.sock"
            uds_srv = _UnixHTTPServer(str(uds_path), _UnixHandler)
            threading.Thread(target=uds_srv.serve_forever, daemon=True).start()

            db_path = t / "state.db"
            store = StateStore(db_path)
            auth = AuthManager(store)
            raw_tok, _ = auth.create_api_token("uds-bench")

            store.upsert_model(
                {
                    "id": "mdl-si",
                    "name": "Smoothinfer UDS",
                    "architecture": "qwen4exp",
                    "local_path": "/tmp/qwen4.gguf",
                    "size_bytes": 1024,
                    "format": "gguf",
                    "quantization": "q8_0",
                }
            )
            store.save_deployment(
                deployment_id="dep-si-uds",
                alias="si-uds",
                model_id="mdl-si",
                engine="smoothinfer",
                config={
                    "listen_port": 19999,  # unreachable TCP port proves traffic goes over AF_UNIX
                    "unix_socket": str(uds_path),
                    "aimee_native": {"enabled": False},
                },
                device_pool=["0000:c3:00.0"],
            )
            store.update_deployment_runtime("dep-si-uds", readiness="ready")
            # When aimee_native is enabled, resolve_deployment_route must NOT bypass via direct UDS
            bypass_check = resolve_deployment_route(
                {
                    "id": "dep-an",
                    "alias": "si-an",
                    "engine": "smoothinfer",
                    "config": {
                        "listen_port": 8080,
                        "unix_socket": str(uds_path),
                        "aimee_native": {"enabled": True, "listen_port": 8180},
                    },
                    "runtime": {"readiness": "ready"},
                }
            )
            self.assertEqual(bypass_check["target_unix_socket"], "")
            self.assertEqual(bypass_check["target_port"], 8180)

            gw = create_gateway_server(
                GatewayConfig(host="127.0.0.1", port=0, state_db_path=db_path)
            )
            threading.Thread(target=gw.serve_forever, daemon=True).start()
            gw_port = gw.server_address[1]
            try:
                c = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
                for ep in ("/v1/chat/completions", "/v1/messages", "/v1/messages"):
                    payload = json.dumps(
                        {"model": "si-uds", "stream": True, "messages": [{"role": "user", "content": "hi"}]}
                    ).encode("utf-8")
                    c.request(
                        "POST",
                        ep,
                        body=payload,
                        headers={
                            "Authorization": f"Bearer {raw_tok}",
                            "Content-Type": "application/json",
                        },
                    )
                    resp = c.getresponse()
                    self.assertEqual(resp.status, 200)
                    data = resp.read()
                    self.assertIn(b"uds-ok", data)
                c.close()
                self.assertEqual(req_count, 3)
                self.assertEqual(conn_count, 1, "expected AF_UNIX keep-alive reuse across all 3 requests")
                self.assertEqual(seen_paths, ["/v1/chat/completions", "/v1/messages", "/v1/messages"])
            finally:
                gw.shutdown()
                gw.server_close()
                uds_srv.shutdown()
                uds_srv.server_close()


    def test_chunked_request_body_forwarding_and_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.db"
            store = StateStore(db)
            auth = AuthManager(store)
            raw_tok, _ = auth.create_api_token("chunk-client")
            store.upsert_model({"id": "mdl-c", "name": "ChunkModel"})

            up = _ReplicaUpstream("chunk-up")
            threading.Thread(target=up.serve_forever, daemon=True).start()
            store.save_deployment(
                deployment_id="dep-c",
                alias="chunk-alias",
                model_id="mdl-c",
                engine="smoothinfer",
                config={"listen_port": up.server_address[1]},
                device_pool=["0000:03:00.0"],
            )
            store.update_deployment_runtime("dep-c", readiness="ready")

            gw = create_gateway_server(GatewayConfig(port=0, state_db_path=db, max_body_bytes=512))
            threading.Thread(target=gw.serve_forever, daemon=True).start()
            gw_port = gw.server_address[1]
            try:
                # 1. Valid multi-chunk JSON body succeeds
                part1 = b'{"model":"chunk-alias","messages":'
                part2 = b'[{"role":"user","content":"hello"}]}'
                chunked = (
                    f"{len(part1):x}\r\n".encode("ascii")
                    + part1
                    + b"\r\n"
                    + f"{len(part2):x}\r\n".encode("ascii")
                    + part2
                    + b"\r\n0\r\n\r\n"
                )
                c = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
                c.putrequest("POST", "/v1/chat/completions")
                c.putheader("Authorization", f"Bearer {raw_tok}")
                c.putheader("Content-Type", "application/json")
                c.putheader("Transfer-Encoding", "chunked")
                c.endheaders()
                c.send(chunked)
                resp = c.getresponse()
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body["replica"], "chunk-up")
                c.close()

                # 2. Oversized chunked body rejected with 413
                big = b"a" * 600
                over_chunked = f"{len(big):x}\r\n".encode("ascii") + big + b"\r\n0\r\n\r\n"
                c2 = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
                c2.putrequest("POST", "/v1/chat/completions")
                c2.putheader("Authorization", f"Bearer {raw_tok}")
                c2.putheader("Content-Type", "application/json")
                c2.putheader("Transfer-Encoding", "chunked")
                c2.endheaders()
                c2.send(over_chunked)
                resp2 = c2.getresponse()
                self.assertEqual(resp2.status, 413)
                resp2.read()
                c2.close()

                # 3. Negative chunk size rejected with 400
                c3 = http.client.HTTPConnection("127.0.0.1", gw_port, timeout=5)
                c3.putrequest("POST", "/v1/chat/completions")
                c3.putheader("Authorization", f"Bearer {raw_tok}")
                c3.putheader("Content-Type", "application/json")
                c3.putheader("Transfer-Encoding", "chunked")
                c3.endheaders()
                c3.send(b"-4\r\n0\r\n\r\n")
                resp3 = c3.getresponse()
                self.assertEqual(resp3.status, 400)
                resp3.read()
                c3.close()
            finally:
                gw.shutdown()
                gw.server_close()
                up.shutdown()
                up.server_close()


if __name__ == "__main__":
    unittest.main()
