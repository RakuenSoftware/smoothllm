"""Tests for M6 evidence-based engine recommendation and matched benchmark suite."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import tempfile
from smoothllm.adapters import (
    HostDevice,
    HostInventory,
    ModelRecord,
    RadianceAdapter,
    StrataAdapter,
    create_default_registry,
)
from smoothllm.recommend import recommend_engine_for_model

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestEngineRecommendation(unittest.TestCase):
    def test_distinguishes_measured_vs_unmeasured_and_honors_override(self) -> None:
        host = HostInventory(
            devices=(
                HostDevice("0000:c3:00.0", "amd", "gfx1100", "RX 7900 XTX", 24 * 1024**3, 24 * 1024**3),
            ),
            total_ram_bytes=128 * 1024**3,
            available_ram_bytes=100 * 1024**3,
            aimee_native_installed=True,
        )
        model = ModelRecord(
            id="mdl-qwen4",
            name="Qwen4 35B A3B",
            architecture="qwen4exp",
            format="safetensors",
            size_bytes=20 * 1024**3,
        )
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        sdir = root / "strata"
        sdir.mkdir()
        (sdir / "hip-rx7900").mkdir()
        (sdir / "hip-rx7900" / "strata-engine").write_bytes(b"elf")
        (sdir / "hip-rx7900" / "strata-q4-lite").write_bytes(b"elf")
        rbin = root / "radiance"
        rbin.write_bytes(b"elf")
        rlib = root / "rlib"
        rlib.mkdir()
        (rlib / "libr3d.so").write_bytes(b"elf")
        reg = create_default_registry(
            radiance=RadianceAdapter(binary_path=rbin, lib_dir=rlib),
            strata=StrataAdapter(lib_dir=sdir),
        )

        # Without measurements: explicitly flags capability_only_no_measurements
        no_data = recommend_engine_for_model(model=model, host=host, registry=reg, benchmarks=[])
        self.assertFalse(no_data["has_measured_evidence"])
        self.assertTrue(all(c["evidence_basis"] == "capability_only_no_measurements" for c in no_data["candidates"]))

        # With measured benchmarks: selects highest measured throughput
        bmk = [
            {
                "engine": "radiance",
                "model_id": "mdl-qwen4",
                "hardware_arch": "gfx1100",
                "measured": True,
                "metrics": {"tg_tok_s": 709.7, "ttft_ms": 140.0, "tok_per_joule": 2.4},
            },
            {
                "engine": "strata",
                "model_id": "mdl-qwen4",
                "hardware_arch": "gfx1100",
                "measured": True,
                "metrics": {"tg_tok_s": 540.0, "ttft_ms": 95.0, "tok_per_joule": 3.1},
            },
        ]
        by_tput = recommend_engine_for_model(
            model=model, host=host, registry=reg, benchmarks=bmk, preference="throughput"
        )
        self.assertTrue(by_tput["has_measured_evidence"])
        self.assertEqual(by_tput["recommended_engine"], "radiance")

        by_lat = recommend_engine_for_model(
            model=model, host=host, registry=reg, benchmarks=bmk, preference="latency"
        )
        self.assertEqual(by_lat["recommended_engine"], "strata")

        by_eff = recommend_engine_for_model(
            model=model, host=host, registry=reg, benchmarks=bmk, preference="efficiency"
        )
        self.assertEqual(by_eff["recommended_engine"], "strata")

        overridden = recommend_engine_for_model(
            model=model,
            host=host,
            registry=reg,
            benchmarks=bmk,
            preference="throughput",
            manual_override="llamacpp",
        )
        self.assertEqual(overridden["recommended_engine"], "radiance")
        self.assertEqual(overridden["selected_engine"], "llamacpp")
        self.assertTrue(overridden["manual_override_applied"])

    def test_managed_engines_benchmark_suite_json_valid(self) -> None:
        suite = json.loads((REPO_ROOT / "bench/suites/0.5-managed-engines.json").read_text(encoding="utf-8"))
        self.assertEqual(suite["engines"], ["llamacpp", "radiance", "strata"])
        self.assertGreaterEqual(len(suite["profiles"]), 4)


if __name__ == "__main__":
    unittest.main()
