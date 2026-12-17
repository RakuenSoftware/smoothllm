"""Tests for the managed multi-engine benchmark runner (M6)."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from smoothllm.managed_bench import execute_managed_benchmark_operation
from smoothllm.state import StateStore


class _FakeInferenceServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self) -> None:
        self.requests_seen = 0
        self.aimee_headers_seen = 0
        super().__init__(("127.0.0.1", 0), _FakeInferenceHandler)


class _FakeInferenceHandler(BaseHTTPRequestHandler):
    server: _FakeInferenceServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        n = int(self.headers.get("Content-Length") or "0")
        _ = self.rfile.read(n)
        self.server.requests_seen += 1
        if self.headers.get("X-Aimee-Persona"):
            self.server.aimee_headers_seen += 1

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Connection", "close")
        self.end_headers()
        for tok in ("tok1", "tok2", "tok3", "tok4"):
            self.wfile.write(f'data: {{"choices":[{{"delta":{{"content":"{tok}"}}}}]}}\n\n'.encode("utf-8"))
            self.wfile.flush()
            time.sleep(0.005)
        self.wfile.write(
            b'data: {"choices":[],"usage":{"prompt_tokens":32,"completion_tokens":4}}\n\n'
            b"data: [DONE]\n\n"
        )
        self.wfile.flush()


class TestManagedBenchmarkEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = StateStore(self.root / "state.db")
        self.store.upsert_model(
            {
                "id": "mdl-qwen4",
                "name": "Qwen4 35B A3B",
                "source_uri": "file:///models/qwen4.rad",
                "architecture": "qwen4exp",
                "local_path": "/models/qwen4.rad",
                "size_bytes": 1024,
            }
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_executes_real_streaming_benchmark_records_sqlite_and_exports_json(self) -> None:
        srv = _FakeInferenceServer()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        try:
            self.store.save_deployment(
                deployment_id="dep-rad",
                alias="qwen4-rad",
                model_id="mdl-qwen4",
                engine="radiance",
                config={
                    "listen_port": port,
                    "aimee_native": {"enabled": True, "listen_port": port},
                },
                device_pool=["0000:c3:00.0"],
            )
            self.store.update_deployment_runtime("dep-rad", readiness="ready")

            op = self.store.create_operation(
                kind="benchmark",
                target_id="radiance:mdl-qwen4:aimee_native_warm_bank",
                state="queued",
            )
            logs: list[str] = []
            bdir = self.root / "benchmarks"
            res = execute_managed_benchmark_operation(
                store=self.store,
                operation_id=op["id"],
                engine="radiance",
                model_id="mdl-qwen4",
                profile_id="aimee_native_warm_bank",
                benchmarks_dir=bdir,
                log_fn=logs.append,
                hardware_arch="gfx1100",
                repeats_override=2,
                concurrency_override=2,
                max_tokens_override=4,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(srv.requests_seen, 4)
            self.assertEqual(srv.aimee_headers_seen, 4)

            bench = res["benchmark"]
            self.assertTrue(bench["measured"])
            self.assertTrue(bench["aimee_native_enabled"])
            self.assertGreater(bench["metrics"]["decode_tok_s"], 0)
            self.assertIsNotNone(bench["metrics"]["ttft_p50_ms"])

            op_after = self.store.get_operation(op["id"])
            assert op_after is not None
            self.assertEqual(op_after["state"], "succeeded")

            exported = bdir / res["source_file"]
            self.assertTrue(exported.is_file())
            raw_json = json.loads(exported.read_text(encoding="utf-8"))
            self.assertEqual(len(raw_json["rounds"]), 2)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_fails_honestly_when_no_running_deployment(self) -> None:
        op = self.store.create_operation(
            kind="benchmark",
            target_id="radiance:mdl-qwen4:short_ctx_single",
            state="queued",
        )
        res = execute_managed_benchmark_operation(
            store=self.store,
            operation_id=op["id"],
            engine="radiance",
            model_id="mdl-qwen4",
            profile_id="short_ctx_single",
            benchmarks_dir=self.root / "benchmarks",
            log_fn=lambda _m: None,
        )
        self.assertFalse(res["ok"])
        op_after = self.store.get_operation(op["id"])
        assert op_after is not None
        self.assertEqual(op_after["state"], "failed")
        self.assertEqual(op_after["error_code"], "no_running_deployment")
        self.assertEqual(self.store.list_benchmarks(), [])


if __name__ == "__main__":
    unittest.main()
