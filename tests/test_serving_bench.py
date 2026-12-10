"""Integration tests for streaming serving latency benchmark (TTFT & ITL)."""

from __future__ import annotations

import json
import threading
import time
import unittest
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from smoothllm.serving_bench import (
    _extract_sse_delta_text,
    compare_serving_runs,
    percentile,
    run_serving_benchmark,
)


class _MockSSEHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        if length > 0:
            self.rfile.read(length)
        self.send_response(int(HTTPStatus.OK))
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for tok in ("NUMA ", "keeps ", "memory ", "local."):
            time.sleep(0.005)
            chunk = json.dumps({"choices": [{"delta": {"content": tok}}]})
            self.wfile.write(f"data: {chunk}\n\n".encode("utf-8"))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class TestServingBench(unittest.TestCase):
    def test_extract_sse_delta_text_supports_content_and_reasoning(self) -> None:
        self.assertEqual(
            _extract_sse_delta_text('data: {"choices":[{"delta":{"content":"hi"}}]}'),
            "hi",
        )
        self.assertEqual(
            _extract_sse_delta_text('data: {"choices":[{"delta":{"reasoning_content":"think"}}]}'),
            "think",
        )
        self.assertEqual(
            _extract_sse_delta_text('data: {"choices":[{"delta":{"reasoning":"step"}}]}'),
            "step",
        )
        self.assertIsNone(_extract_sse_delta_text("data: [DONE]"))

    def test_percentile_interpolation(self) -> None:
        self.assertAlmostEqual(percentile([10.0, 20.0, 30.0, 40.0], 50), 25.0)
        self.assertAlmostEqual(percentile([10.0], 99), 10.0)

    def test_run_serving_benchmark_against_mock_sse_server(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _MockSSEHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            res = run_serving_benchmark(
                url=f"http://127.0.0.1:{port}/v1/chat/completions",
                model="mock-model",
                max_tokens=16,
                requests=4,
                concurrency=2,
                warmup=1,
            )
            summary = res["summary"]
            self.assertEqual(summary["requests_ok"], 4)
            self.assertEqual(summary["requests_failed"], 0)
            self.assertGreater(summary["ttft_ms"]["p50"], 0.0)
            self.assertGreater(summary["inter_token_latency_ms"]["p99"], 0.0)
            self.assertGreater(summary["requests_per_sec"], 0.0)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_compare_serving_runs_computes_deltas_and_warns_on_mismatch(self) -> None:
        base = {
            "model": "qwen-7b",
            "parameters": {"max_tokens": 64, "concurrency": 4, "requests": 20},
            "system": {"kernel": {"release": "6.12"}},
            "summary": {
                "requests_per_sec": 10.0,
                "ttft_ms": {"mean": 100.0, "p50": 90.0, "p95": 120.0, "p99": 150.0},
                "inter_token_latency_ms": {"mean": 20.0, "p50": 18.0, "p95": 25.0, "p99": 30.0},
            },
        }
        cand = {
            "model": "qwen-7b",
            "parameters": {"max_tokens": 64, "concurrency": 4, "requests": 20},
            "system": {"kernel": {"release": "7.2.15-87-smoothkernel"}},
            "summary": {
                "requests_per_sec": 11.0,
                "ttft_ms": {"mean": 80.0, "p50": 72.0, "p95": 100.0, "p99": 120.0},
                "inter_token_latency_ms": {"mean": 18.0, "p50": 16.2, "p95": 22.0, "p99": 27.0},
            },
        }
        diff = compare_serving_runs(base, cand)
        self.assertTrue(diff["valid_controlled_comparison"])
        self.assertAlmostEqual(diff["ttft_ms"]["p99"]["delta_pct"], -20.0)
        self.assertAlmostEqual(diff["requests_per_sec"]["delta_pct"], 10.0)

        cand["parameters"]["concurrency"] = 8
        diff_warn = compare_serving_runs(base, cand)
        self.assertFalse(diff_warn["valid_controlled_comparison"])
        self.assertEqual(len(diff_warn["warnings"]), 1)


if __name__ == "__main__":
    unittest.main()
