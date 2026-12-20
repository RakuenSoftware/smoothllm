"""Unit tests for GGUF -> smooth-radiance native speed pipeline in RadianceAdapter."""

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


class TestRadianceGgufFastPath(unittest.TestCase):
    def test_load_workers_scales_and_caps_at_48(self) -> None:
        self.assertEqual(choose_radiance_load_workers(4), 2)
        self.assertEqual(choose_radiance_load_workers(16), 14)
        self.assertEqual(choose_radiance_load_workers(64), 48)
        self.assertEqual(choose_radiance_load_workers(128), 48)

    def test_gguf_prepare_artifact_emits_native_repack_and_load_workers(self) -> None:
        adapter = RadianceAdapter()
        model = ModelRecord(
            id="qwen4-35b-a3b",
            name="Qwen4 35B A3B",
            format="gguf",
            local_path="/var/lib/smoothllm/models/qwen4-35b-a3b-q6_k.gguf",
            size_bytes=28 * 1024**3,
            architecture="qwen4",
            quantization="q6_k",
        )
        with tempfile.TemporaryDirectory() as tmp:
            req = ArtifactPrepRequest(
                model=model,
                target_dir=Path(tmp),
                quantization="iq6r",
                target_arch="gfx1100",
                converter_version="2.11.0.31",
                options={"load_workers": 48},
                dry_run=True,
            )
            res = adapter.prepare_artifact(req)
            self.assertFalse(res.ready)
            self.assertTrue(res.artifact_path.endswith("qwen4-35b-a3b-iq6r-gfx1100.rad"))
            self.assertIn("--repack-layout", res.converter_argv)
            self.assertIn("native", res.converter_argv)
            self.assertIn("--load-workers", res.converter_argv)
            self.assertIn("48", res.converter_argv)
            self.assertTrue(any("GGUF source repacked" in n for n in res.notes))

    def test_validate_and_render_injects_load_workers_tune_db_and_ram_banks(self) -> None:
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
            self.assertIn("load-workers:", spec.config_files["radiance.yaml"])
            self.assertIn("ngram-placement: ram=/run/radiance-ngram", spec.config_files["radiance.yaml"])
            self.assertEqual(spec.env["RADIANCE_TUNE_DB"], str(tune_db))
            self.assertEqual(spec.env["SMOOTHLLM_RAM_BANKS"], "16")
            self.assertEqual(spec.env["OMP_PROC_BIND"], "spread")
            self.assertTrue(spec.effective_config["source_is_gguf"])
            self.assertEqual(spec.effective_config["tune_db"], str(tune_db))


if __name__ == "__main__":
    unittest.main()
