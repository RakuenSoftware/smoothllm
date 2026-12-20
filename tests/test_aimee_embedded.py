"""Unit tests for Embedded Aimee auto-configuration with smooth-radiance."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from smoothllm.aimee_embedded import (
    configure_embedded_aimee,
    discover_smooth_radiance,
    merge_env_file,
    render_embedded_aimee_yaml,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestEmbeddedAimeeAutoConfigure(unittest.TestCase):
    def test_discover_smooth_radiance_from_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "radiance.yaml"
            cfg.write_text(
                "server:\n"
                "  host: 0.0.0.0\n"
                "  port: 8012\n"
                "models:\n"
                "  nemochonk-nano-95b:\n"
                "    model: /opt/bench/models/NemoChonk\n"
                "    tp: 2\n",
                encoding="utf-8",
            )
            ep = discover_smooth_radiance(radiance_config_path=cfg, probe_live=False)
            self.assertEqual(ep.port, 8012)
            self.assertEqual(ep.base_url, "http://127.0.0.1:8012/v1")
            self.assertEqual(ep.default_model, "nemochonk-nano-95b")
            self.assertEqual(ep.models, ("nemochonk-nano-95b",))
            self.assertEqual(ep.source, "radiance_yaml")

    def test_configure_embedded_aimee_writes_yaml_provider_and_preserves_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            cfg = t / "radiance.yaml"
            cfg.write_text(
                "server:\n  port: 8000\nmodels:\n  qwen4-35b-a3b:\n    model: /models/qwen4.gguf\n",
                encoding="utf-8",
            )
            aimee_home = t / "var-lib-aimee"
            env_file = t / "default-smoothllm-aimee-server"
            env_file.write_text(
                "# Operator upstream override\n"
                "AIMEE_UPSTREAM_URL=https://aimee.example.internal:8743\n"
                "AIMEE_LOCAL_LLM_MODEL=stale-model\n",
                encoding="utf-8",
            )

            res = configure_embedded_aimee(
                aimee_home=aimee_home,
                env_file=env_file,
                radiance_config_path=cfg,
                probe_live=False,
                apply=True,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["applied"])
            self.assertTrue(res["yaml_written"])

            yaml_text = (aimee_home / "aimee.yaml").read_text(encoding="utf-8")
            self.assertIn("deployment_profile: embedded", yaml_text)
            self.assertIn("default: smooth-radiance", yaml_text)
            self.assertIn("base_url: http://127.0.0.1:8000/v1", yaml_text)
            self.assertIn("model: qwen4-35b-a3b", yaml_text)

            provider_doc = json.loads((aimee_home / "smoothllm-provider.json").read_text(encoding="utf-8"))
            self.assertEqual(provider_doc["deployment_profile"], "embedded")
            self.assertEqual(provider_doc["web_base_path"], "/aimee-app")
            self.assertEqual(provider_doc["radiance"]["default_model"], "qwen4-35b-a3b")

            env_text = env_file.read_text(encoding="utf-8")
            self.assertIn("AIMEE_UPSTREAM_URL=https://aimee.example.internal:8743", env_text)
            self.assertIn("AIMEE_LOCAL_LLM_MODEL=qwen4-35b-a3b", env_text)
            self.assertIn("AIMEE_LOCAL_LLM_URL=http://127.0.0.1:8000/v1", env_text)
            self.assertIn("AIMEE_DEFAULT_PROVIDER=smooth-radiance", env_text)

            # Custom operator aimee.yaml (without managed header) is preserved unless overwrite_yaml=True
            (aimee_home / "aimee.yaml").write_text("# custom operator config\naimee:\n  deployment_profile: embedded\n", encoding="utf-8")
            res2 = configure_embedded_aimee(
                aimee_home=aimee_home,
                env_file=env_file,
                radiance_config_path=cfg,
                probe_live=False,
                apply=True,
            )
            self.assertFalse(res2["yaml_written"])
            self.assertIn("# custom operator config", (aimee_home / "aimee.yaml").read_text(encoding="utf-8"))

    def test_systemd_unit_and_packaging_no_dpkg_overlap(self) -> None:
        unit = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-server.service").read_text(encoding="utf-8")
        self.assertIn("After=network-online.target postgresql.service radiance.service", unit)
        self.assertIn("ExecStartPre=-/usr/bin/smoothllm-aimee-configure --apply", unit)
        self.assertIn("ExecStart=/usr/bin/aimee-embedded-entrypoint", unit)
        self.assertIn("AIMEE_MODULES_DIR=/usr/libexec/smoothllm/aimee-modules", unit)

        compile_sh = (REPO_ROOT / "packaging/compile-backend.sh").read_text(encoding="utf-8")
        self.assertNotIn(
            'install -m 0644 "${REPO_ROOT}/packaging/systemd/smoothllm-aimee-server.service"',
            compile_sh,
        )

    def test_merge_env_file_replaces_in_place_and_appends_missing(self) -> None:
        merged = merge_env_file("A=1\nB=2\n", {"B": "20", "C": "30"})
        self.assertEqual(merged, "A=1\nB=20\nC=30\n")

    def test_render_embedded_aimee_yaml_disables_ensemble(self) -> None:
        ep = discover_smooth_radiance(radiance_config_path=Path("/nonexistent/radiance.yaml"), probe_live=False)
        rendered = render_embedded_aimee_yaml(ep)
        self.assertIn("enabled: false", rendered)


if __name__ == "__main__":
    unittest.main()
