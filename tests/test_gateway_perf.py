"""Unit tests for smoothllm-gateway streaming hot-path optimizations."""

from __future__ import annotations

import json
import unittest

from smoothllm.gateway import (
    FAST_JSON_SCAN_THRESHOLD_BYTES,
    _GatewayRequestHandler,
    _extract_route_fields,
)


class TestGatewayPerfOptimizations(unittest.TestCase):
    def test_disable_nagle_algorithm_enabled(self) -> None:
        self.assertTrue(_GatewayRequestHandler.disable_nagle_algorithm)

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


if __name__ == "__main__":
    unittest.main()
