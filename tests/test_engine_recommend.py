"""Tests for M6 benchmark-driven engine selection and experimental heterogeneous AMD tuple."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from smoothllm.adapters import (
    HostDevice,
    HostInventory,
    LlamaCppAdapter,
    ModelRecord,
    RadianceAdapter,
    create_default_registry,
)
from smoothllm.engine_recommend import recommend_engine_for_model
from smoothllm.state import StateStore
from smoothllm.tuples import load_tuple

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestEngineRecommendAndExperimentalTuple(unittest.TestCase):
    def test_distinguishes_measured_benchmarks_from_no_data_and_honors_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            store = StateStore(t / "state.db")

            # Fake installed binaries for llama.cpp and Radiance
            llama_bin = t / "llama-server"
            llama_bin.write_text("#!/bin/sh\necho b1\n", encoding="utf-8")
            lp = t / "lp"
            lp.mkdir()
            (lp / "libggml-hip.so").write_bytes(b"so")

            rad_bin = t / "radiance"
            rad_bin.write_text("#!/bin/sh\necho 2.10.1\n", encoding="utf-8")
            rl = t / "rl"
            rl.mkdir()
            (rl / "libr3d.so").write_bytes(b"so")

            reg = create_default_registry(
                llamacpp=LlamaCppAdapter(binary_path=llama_bin, plugin_dir=lp),
                radiance=RadianceAdapter(binary_path=rad_bin, lib_dir=rl),
            )
            host = HostInventory(
                devices=(HostDevice("0000:c3:00.0", "amd", "gfx1100", "XTX 0", 24 * 1024**3, 24 * 1024**3),),
                total_ram_bytes=128 * 1024**3,
                available_ram_bytes=100 * 1024**3,
                aimee_native_installed=True,
            )
            model = ModelRecord(
                id="mdl-g4",
                name="Gemma4 E4B",
                architecture="gemma4",
                format="gguf",
                size_bytes=5 * 1024**3,
                metadata={"format": "gguf", "num_hidden_layers": 42, "num_key_value_heads": 4, "head_dim": 256},
            )

            # Before any measured benchmark, evidence_status MUST be no_measured_data
            rec0 = recommend_engine_for_model(store=store, registry=reg, model=model, host=host)
            self.assertEqual(rec0["evidence_status"], "no_measured_data")
            self.assertIn(rec0["recommended_engine"], ("llamacpp", "radiance"))

            # Record a non-measured target entry -> MUST NOT become measured evidence!
            store.record_benchmark(
                engine="radiance",
                model_id=model.id,
                hardware_arch="gfx1100",
                metrics={"decode_tok_s": 999.0},
                measured=False,
            )
            rec_target = recommend_engine_for_model(store=store, registry=reg, model=model, host=host)
            self.assertEqual(rec_target["evidence_status"], "no_measured_data")

            # Record real measured benchmarks for both engines
            store.record_benchmark(
                engine="llamacpp",
                model_id=model.id,
                hardware_arch="gfx1100",
                metrics={"decode_tok_s": 110.0, "ttft_p50_ms": 42.0},
                measured=True,
            )
            store.record_benchmark(
                engine="radiance",
                model_id=model.id,
                hardware_arch="gfx1100",
                metrics={"decode_tok_s": 165.0, "ttft_p50_ms": 28.0},
                measured=True,
            )
            rec_measured = recommend_engine_for_model(store=store, registry=reg, model=model, host=host)
            self.assertEqual(rec_measured["evidence_status"], "measured")
            self.assertEqual(rec_measured["recommended_engine"], "radiance")

            # Explicit manual override
            rec_override = recommend_engine_for_model(
                store=store,
                registry=reg,
                model=model,
                host=host,
                manual_override_engine="llamacpp",
            )
            self.assertTrue(rec_override["manual_override_applied"])
            self.assertEqual(rec_override["recommended_engine"], "llamacpp")

            # Multi-GPU placement & DPM recommendations
            dual_host = HostInventory(
                devices=(
                    HostDevice("0000:c3:00.0", "amd", "gfx1100", "XTX 0", 24 * 1024**3, 24 * 1024**3),
                    HostDevice("0000:c4:00.0", "amd", "gfx1100", "XTX 1", 24 * 1024**3, 24 * 1024**3),
                ),
                total_ram_bytes=256 * 1024**3,
                available_ram_bytes=220 * 1024**3,
                aimee_native_installed=True,
            )
            # Small 5 GiB model fits on 1 card -> throughput prefers 2x replicas, latency prefers TP
            rec_rep = recommend_engine_for_model(
                store=store, registry=reg, model=model, host=dual_host, preference="throughput", max_num_seqs=4
            )
            self.assertEqual(rec_rep["recommended_placement"], "replicas")
            self.assertEqual(rec_rep["recommended_dpm_policy"], "compute_auto")
            self.assertIsNotNone(rec_rep["recommended_tune_db_action"])

            rec_lat = recommend_engine_for_model(
                store=store, registry=reg, model=model, host=dual_host, preference="latency", max_num_seqs=1
            )
            self.assertEqual(rec_lat["recommended_placement"], "tensor_parallel")

            # Large 36 GiB model exceeds single 24 GiB card -> tensor_parallel even for throughput
            big_model = ModelRecord(
                id="mdl-big",
                name="Qwen4 35B Q8",
                architecture="qwen4exp",
                format="gguf",
                size_bytes=36 * 1024**3,
                metadata={"format": "gguf", "num_hidden_layers": 48, "num_key_value_heads": 2, "head_dim": 256},
            )
            rec_big = recommend_engine_for_model(
                store=store, registry=reg, model=big_model, host=dual_host, preference="throughput", max_num_seqs=4
            )
            self.assertEqual(rec_big["recommended_placement"], "tensor_parallel")

    def test_experimental_heterogeneous_amd_tuple_loads_cleanly(self) -> None:
        spec = load_tuple(REPO_ROOT / "tuples/0.5-gfx1100-gfx906-experimental.json")
        self.assertEqual(spec["tier"], "experimental")
        self.assertEqual(spec["hardware"]["gpu_arch"], "gfx1100+gfx906")
        self.assertIn("HSA_OVERRIDE_GFX_VERSION", spec["guardrails"]["forbid_global_env"])
        self.assertEqual(spec["stacks"]["rocm"]["install_prefix"], "/opt/smoothllm/therock")


if __name__ == "__main__":
    unittest.main()
