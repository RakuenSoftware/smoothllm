"""Unit tests for native zero-conversion GGUF execution in RadianceAdapter."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from smoothllm.adapters.base import (
    ArtifactPrepRequest,
    DeploymentIntent,
    HostDevice,
    HostInventory,
    InstallationReport,
    ModelRecord,
)
from smoothllm.adapters.radiance import (
    RadianceAdapter,
    choose_radiance_load_workers,
    resolve_rad_tune_db,
)


class TestRadianceNativeGguf(unittest.TestCase):
    def test_load_workers_scales_and_caps_at_48(self) -> None:
        self.assertEqual(choose_radiance_load_workers(4), 2)
        self.assertEqual(choose_radiance_load_workers(16), 14)
        self.assertEqual(choose_radiance_load_workers(64), 48)
        self.assertEqual(choose_radiance_load_workers(128), 48)

    def test_gguf_is_native_without_conversion_phase(self) -> None:
        adapter = RadianceAdapter()
        host = HostInventory(
            total_ram_bytes=256 * 1024**3,
            available_ram_bytes=200 * 1024**3,
            devices=(
                HostDevice(
                    device_id="gpu0",
                    vendor="amd",
                    name="Radeon RX 7900 XTX",
                    arch="gfx1100",
                    total_vram_bytes=24 * 1024**3,
                    free_vram_bytes=24 * 1024**3,
                ),
            ),
        )
        install = InstallationReport(
            engine_id="radiance",
            installed=True,
            binary_path="/usr/bin/radiance",
            version="2.11.0.31",
            binary_sha256="abc123",
            backends=("therock-hip",),
            plugins={"kernels": ("libr3d.so",)},
        )
        model = ModelRecord(
            id="qwen4-35b-a3b",
            name="Qwen4 35B A3B",
            format="gguf",
            local_path="/var/lib/smoothllm/models/qwen4-35b-a3b-q4_k_m.gguf",
            size_bytes=20 * 1024**3,
            architecture="qwen4",
            quantization="q4_k_m",
        )
        compat = adapter.inspect_model(model, install, host)
        self.assertTrue(compat.compatible)
        self.assertFalse(compat.requires_conversion)
        self.assertEqual(compat.target_format, "gguf")
        self.assertEqual(compat.reasons, ())

        with tempfile.TemporaryDirectory() as tmp:
            req = ArtifactPrepRequest(
                model=model,
                target_dir=Path(tmp),
                quantization="q4_k_m",
                target_arch="gfx1100",
                converter_version="2.11.0.31",
                dry_run=True,
            )
            res = adapter.prepare_artifact(req)
            self.assertTrue(res.ready)
            self.assertEqual(res.converter_argv, ())
            self.assertEqual(res.artifact_path, model.local_path)
            self.assertEqual(res.disk_bytes, model.size_bytes)

    def test_non_native_safetensors_still_plans_rad_convert(self) -> None:
        adapter = RadianceAdapter()
        model = ModelRecord(
            id="qwen4-35b-a3b-st",
            name="Qwen4 35B A3B Safetensors",
            format="safetensors",
            local_path="/var/lib/smoothllm/models/qwen4-35b-a3b",
            size_bytes=70 * 1024**3,
            architecture="qwen4",
            quantization="bf16",
        )
        with tempfile.TemporaryDirectory() as tmp:
            req = ArtifactPrepRequest(
                model=model,
                target_dir=Path(tmp),
                quantization="bf16",
                target_arch="gfx1100",
                converter_version="2.11.0.31",
                dry_run=True,
            )
            res = adapter.prepare_artifact(req)
            self.assertFalse(res.ready)
            self.assertTrue(res.converter_argv[0].endswith("rad-convert"))
            self.assertIn("--plan-only", res.converter_argv)
            self.assertIn("-o", res.converter_argv)

    def test_validate_and_render_runs_gguf_directly_with_tuning_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rad_home = Path(tmp) / "radiance"
            tune_dir = rad_home / "tune"
            tune_dir.mkdir(parents=True)
            tune_db = tune_dir / "gfx1100.db"
            tune_db.write_text("tuned", encoding="utf-8")

            self.assertEqual(
                resolve_rad_tune_db(arch="gfx1100", radiance_home=rad_home),
                str(tune_db),
            )

            adapter = RadianceAdapter()
            host = HostInventory(
                total_ram_bytes=256 * 1024**3,
                available_ram_bytes=200 * 1024**3,
                devices=(
                    HostDevice(
                        device_id="gpu0",
                        vendor="amd",
                        name="Radeon RX 7900 XTX",
                        arch="gfx1100",
                        total_vram_bytes=24 * 1024**3,
                        free_vram_bytes=24 * 1024**3,
                    ),
                ),
            )
            model = ModelRecord(
                id="qwen3-gguf",
                name="Qwen3 GGUF",
                format="gguf",
                local_path="/var/lib/smoothllm/models/qwen3.gguf",
                size_bytes=8 * 1024**3,
                architecture="qwen3",
                quantization="q4_k_m",
            )
            install = InstallationReport(
                engine_id="radiance",
                installed=True,
                binary_path="/usr/bin/radiance",
                version="2.11.0.31",
                binary_sha256="abc123",
                backends=("hip",),
                details={"radiance_home": str(rad_home)},
            )
            intent = DeploymentIntent(
                deployment_id="dep-gguf-rad",
                alias="qwen3-fast",
                engine_id="radiance",
                model_id=model.id,
                device_pool=("gpu0",),
                backend="hip",
                extra_options={"ngram_placement": "ram=/run/radiance-ngram"},
            )
            plan = adapter.estimate_resources(intent, model, host)
            spec = adapter.validate_and_render(intent, model, plan, install, host)
            self.assertTrue(spec.valid, spec.issues)
            self.assertIn("model: /var/lib/smoothllm/models/qwen3.gguf", spec.config_files["radiance.yaml"])
            self.assertIn("load-workers:", spec.config_files["radiance.yaml"])
            self.assertIn("draft-window: fixed", spec.config_files["radiance.yaml"])
            self.assertIn("draft-depth: fixed", spec.config_files["radiance.yaml"])
            self.assertIn("draft-depth-load: on", spec.config_files["radiance.yaml"])
            self.assertIn("draft-depth-load-from: 2", spec.config_files["radiance.yaml"])
            self.assertIn("draft-depth-load-min: 0", spec.config_files["radiance.yaml"])
            self.assertIn("ngram-placement: ram=/run/radiance-ngram", spec.config_files["radiance.yaml"])
            self.assertEqual(spec.env["RADIANCE_TUNE_DB"], str(tune_db))
            self.assertEqual(spec.env["SMOOTHLLM_RAM_BANKS"], "16")
            self.assertEqual(spec.env["OMP_PROC_BIND"], "spread")
            self.assertEqual(spec.env["GPU_MAX_ALLOC_PERCENT"], "100")
            self.assertEqual(spec.env["GPU_MAX_HEAP_SIZE"], "100")
            self.assertEqual(spec.env["RADIANCE_HC_WRITE_READ"], "0")
            self.assertEqual(spec.env["MALLOC_ARENA_MAX"], "2")

            long_intent = DeploymentIntent(
                deployment_id="dep-gguf-long",
                alias="qwen3-long",
                engine_id="radiance",
                model_id=model.id,
                device_pool=("gpu0",),
                backend="hip",
                max_tokens_per_seq=131072,
            )
            long_plan = adapter.estimate_resources(long_intent, model, host)
            long_spec = adapter.validate_and_render(long_intent, model, long_plan, install, host)
            self.assertIn("mtp-window: 8192", long_spec.config_files["radiance.yaml"])
            self.assertTrue(spec.effective_config["source_is_gguf"])
            self.assertEqual(spec.effective_config["tune_db"], str(tune_db))


if __name__ == "__main__":
    unittest.main()
