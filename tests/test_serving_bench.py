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
    _parse_sse_event,
    compare_serving_repeats,
    compare_serving_runs,
    percentile,
    run_serving_benchmark,
    run_single_streaming_request,
    summarize_serving_results,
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

    def test_cut_stream_after_one_chunk_fails_as_interrupted(self) -> None:
        class _TruncatedSSEHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                if length > 0:
                    self.rfile.read(length)
                self.send_response(int(HTTPStatus.OK))
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunk = json.dumps({"choices": [{"delta": {"content": "partial"}}]})
                self.wfile.write(f"data: {chunk}\n\n".encode("utf-8"))
                self.wfile.flush()
                # Close without [DONE] or finish_reason

        server = ThreadingHTTPServer(("127.0.0.1", 0), _TruncatedSSEHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            rec = run_single_streaming_request(
                url=f"http://127.0.0.1:{port}/v1/chat/completions",
                model="mock-model",
                prompt="test",
            )
            self.assertFalse(rec["ok"])
            self.assertEqual(rec["status"], "interrupted")
            self.assertEqual(rec["chunk_count"], 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_usage_tokens_agree_across_chunking_and_separate_reasoning_clock(self) -> None:
        class _UsageReasoningHandler(BaseHTTPRequestHandler):
            mode = "four_chunks"

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                if length > 0:
                    self.rfile.read(length)
                self.send_response(int(HTTPStatus.OK))
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if self.mode == "four_chunks":
                    events = [
                        {"choices": [{"delta": {"reasoning_content": "t1"}}]},
                        {"choices": [{"delta": {"content": "a1"}}]},
                        {"choices": [{"delta": {"content": "a2"}}]},
                        {"choices": [{"delta": {"content": "a3"}, "finish_reason": "stop"}]},
                        {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 4}},
                    ]
                else:
                    events = [
                        {"choices": [{"delta": {"reasoning_content": "t1"}}]},
                        {"choices": [{"delta": {"content": "a1a2a3"}, "finish_reason": "stop"}]},
                        {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 4}},
                    ]
                for ev in events:
                    time.sleep(0.005)
                    self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), _UsageReasoningHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            _UsageReasoningHandler.mode = "four_chunks"
            rec4 = run_single_streaming_request(
                url=f"http://127.0.0.1:{port}/v1/chat/completions",
                model="mock-model",
                prompt="test",
            )
            _UsageReasoningHandler.mode = "two_chunks"
            rec2 = run_single_streaming_request(
                url=f"http://127.0.0.1:{port}/v1/chat/completions",
                model="mock-model",
                prompt="test",
            )
            self.assertTrue(rec4["ok"])
            self.assertTrue(rec2["ok"])
            self.assertEqual(rec4["completion_tokens"], 4)
            self.assertEqual(rec2["completion_tokens"], 4)
            self.assertIsNotNone(rec4["first_reasoning_ms"])
            self.assertIsNotNone(rec4["first_content_ms"])
            self.assertGreater(rec4["first_content_ms"], rec4["first_reasoning_ms"])

            sum4 = summarize_serving_results([rec4], elapsed_s=1.0)
            sum2 = summarize_serving_results([rec2], elapsed_s=1.0)
            self.assertEqual(sum4["completion_tokens_per_sec"], 4.0)
            self.assertEqual(sum2["completion_tokens_per_sec"], 4.0)
            self.assertEqual(sum4["usage_coverage"], 1.0)
            self.assertEqual(sum4["chunks_per_sec"], 4.0)
            self.assertEqual(sum2["chunks_per_sec"], 2.0)

            # Missing usage on any successful request must leave completion_tokens_per_sec as None
            no_usage = dict(rec4, completion_tokens=None)
            sum_partial = summarize_serving_results([rec4, no_usage], elapsed_s=1.0)
            self.assertEqual(sum_partial["usage_coverage"], 0.5)
            self.assertIsNone(sum_partial["completion_tokens_per_sec"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_per_reply_max_gap_and_compare_rejects_partial_failures(self) -> None:
        # 100 replies with 127 gaps of 10ms and one 500ms pause
        gaps = [10.0] * 127 + [500.0]
        rec = {
            "ok": True,
            "ttft_ms": 20.0,
            "inter_chunk_ms": gaps,
            "itl_ms": gaps,
            "total_ms": 20.0 + sum(gaps),
            "chunk_count": 129,
        }
        short_rec = {
            "ok": True,
            "ttft_ms": 15.0,
            "inter_chunk_ms": [],
            "itl_ms": [],
            "total_ms": 15.0,
            "chunk_count": 1,
        }
        summary = summarize_serving_results([rec] * 100 + [short_rec], elapsed_s=10.0)
        self.assertEqual(summary["inter_chunk_latency_ms"]["p99"], 10.0)
        self.assertEqual(summary["max_gap_per_request_ms"]["p99"], 500.0)
        self.assertEqual(summary["short_replies_without_gap"], 1)

        # Half-timeout fixture: candidate drops all 200ms requests
        base_rows = [
            {"ok": True, "ttft_ms": d, "inter_chunk_ms": [10.0], "total_ms": d + 10.0, "chunk_count": 2}
            for d in (20.0, 200.0) * 50
        ]
        cand_rows = [
            {"ok": False, "status": "error", "error": "timeout"}
            if d == 200.0
            else {"ok": True, "ttft_ms": d, "inter_chunk_ms": [10.0], "total_ms": d + 10.0, "chunk_count": 2}
            for d in (20.0, 200.0) * 50
        ]
        base_run = {
            "model": "fixture",
            "parameters": {"max_tokens": 2, "concurrency": 100, "requests": 100},
            "summary": summarize_serving_results(base_rows, elapsed_s=1.0),
        }
        cand_run = {
            "model": "fixture",
            "parameters": {"max_tokens": 2, "concurrency": 100, "requests": 100},
            "summary": summarize_serving_results(cand_rows, elapsed_s=1.0),
        }
        diff = compare_serving_runs(base_run, cand_run)
        self.assertFalse(diff["valid_controlled_comparison"])
        self.assertTrue(any("failed/interrupted" in w for w in diff["warnings"]))
        self.assertTrue(any("successful request count mismatch" in w for w in diff["warnings"]))

    def test_open_loop_arrivals_deadlines_and_server_manifest(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _MockSSEHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            manifest = {"system": {"kernel": {"release": "7.4.0-rc6-smoothllm"}}}
            res = run_serving_benchmark(
                url=f"http://127.0.0.1:{port}/v1/chat/completions",
                model="mock-model",
                prompts=["Prompt A", "Prompt B", "Prompt C"],
                max_tokens=16,
                requests=4,
                concurrency=4,
                warmup=0,
                arrival_rate_rps=50.0,
                arrival_mode="constant",
                ttft_deadline_ms=500.0,
                total_deadline_ms=1000.0,
                server_manifest=manifest,
            )
            self.assertEqual(res["parameters"]["unique_prompts"], 3)
            self.assertEqual(res["parameters"]["arrival_mode"], "constant")
            self.assertEqual(res["summary"]["on_time_requests"], 4)
            self.assertEqual(res["summary"]["on_time_fraction"], 1.0)
            self.assertGreater(res["summary"]["on_time_requests_per_sec"], 0.0)
            self.assertIsNotNone(res["summary"]["dispatch_lag_ms"])

            diff = compare_serving_runs(res, res)
            self.assertEqual(diff["baseline_kernel"], "7.4.0-rc6-smoothllm")
            self.assertEqual(diff["kernel_source"]["baseline"], "server_manifest")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_on_time_fraction_keeps_failed_requests_in_denominator_and_repeat_variance_rule(self) -> None:
        rows = [
            {"ok": True, "ttft_ms": 10.0, "total_ms": 50.0, "inter_chunk_ms": [5.0], "chunk_count": 2},
            {"ok": True, "ttft_ms": 10.0, "total_ms": 200.0, "inter_chunk_ms": [5.0], "chunk_count": 2},
            {"ok": False, "status": "error", "error": "timeout"},
            {"ok": False, "status": "interrupted", "error": "eof"},
        ]
        summary = summarize_serving_results(rows, elapsed_s=1.0, ttft_deadline_ms=50.0, total_deadline_ms=100.0)
        self.assertEqual(summary["on_time_requests"], 1)
        self.assertEqual(summary["on_time_fraction"], 0.25)

        base_runs = [
            {"summary": {"requests_failed": 0, "requests_per_sec": 10.0, "ttft_ms": {"p99": 100.0}}},
            {"summary": {"requests_failed": 0, "requests_per_sec": 10.2, "ttft_ms": {"p99": 102.0}}},
            {"summary": {"requests_failed": 0, "requests_per_sec": 9.8, "ttft_ms": {"p99": 98.0}}},
        ]
        cand_runs = [
            {"summary": {"requests_failed": 0, "requests_per_sec": 12.0, "ttft_ms": {"p99": 80.0}}},
            {"summary": {"requests_failed": 0, "requests_per_sec": 12.2, "ttft_ms": {"p99": 82.0}}},
            {"summary": {"requests_failed": 0, "requests_per_sec": 11.8, "ttft_ms": {"p99": 78.0}}},
        ]
        rep = compare_serving_repeats(base_runs, cand_runs, sigma_threshold=2.0)
        self.assertTrue(rep["valid_controlled_comparison"])
        self.assertEqual(rep["metrics"]["requests_per_sec"]["verdict"], "improved")
        self.assertEqual(rep["metrics"]["ttft_p99_ms"]["verdict"], "improved")


if __name__ == "__main__":
    unittest.main()
