"""Unit tests for Radiance YAML configuration, validation, and systemd control."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from smoothllm.radiance import (
    configure_radiance,
    control_radiance_service,
    inspect_radiance,
    parse_radiance_yaml,
    update_radiance_yaml,
    validate_radiance_config,
)

SAMPLE_YAML = """# SmoothLLM Radiance config
model: /models/qwen4-iq6r
tp: 2
kv-cache-dtype: i8 # 8-bit KV cache
max-num-seqs: 8
max-model-len: 131072
host: 0.0.0.0
port: 8000
"""


class TestRadiance(unittest.TestCase):
    def test_parse_and_update_radiance_yaml_preserves_comments(self) -> None:
        parsed = parse_radiance_yaml(SAMPLE_YAML)
        self.assertEqual(parsed["model"], "/models/qwen4-iq6r")
        self.assertEqual(parsed["tp"], 2)
        self.assertEqual(parsed["kv-cache-dtype"], "i8")
        self.assertEqual(parsed["max-num-seqs"], 8)
        self.assertEqual(parsed["max-model-len"], 131072)

        updated = update_radiance_yaml(
            SAMPLE_YAML,
            {"kv-cache-dtype": "bf16", "max-num-seqs": 4, "extra-key": "ok"},
        )
        self.assertIn("# SmoothLLM Radiance config", updated)
        reparsed = parse_radiance_yaml(updated)
        self.assertEqual(reparsed["kv-cache-dtype"], "bf16")
        self.assertEqual(reparsed["max-num-seqs"], 4)
        self.assertEqual(reparsed["extra-key"], "ok")
        self.assertEqual(reparsed["tp"], 2)

    def test_validate_radiance_config_static_and_with_mock_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_bin = Path(tmp) / "no-radiance"
            ok = validate_radiance_config(SAMPLE_YAML, binary_path=missing_bin)
            self.assertTrue(ok["valid"])
            self.assertFalse(ok["checked_with_binary"])

            bad = validate_radiance_config("kv-cache-dtype: invalid\n", binary_path=missing_bin)
            self.assertFalse(bad["valid"])

            bad_tp = validate_radiance_config("tp: 0\n", binary_path=missing_bin)
            self.assertFalse(bad_tp["valid"])

            # Mock radiance binary that checks for --config and --check
            mock_bin = Path(tmp) / "radiance"
            mock_bin.write_text(
                "#!/bin/sh\n"
                "grep -q 'kv-cache-dtype: i8' \"$2\" && exit 0\n"
                "echo 'bad config' >&2; exit 2\n",
                encoding="utf-8",
            )
            os.chmod(mock_bin, stat.S_IRWXU)

            ok_bin = validate_radiance_config(SAMPLE_YAML, binary_path=mock_bin)
            self.assertTrue(ok_bin["valid"])
            self.assertTrue(ok_bin["checked_with_binary"])

            fail_bin = validate_radiance_config("kv-cache-dtype: bf16\n", binary_path=mock_bin)
            self.assertFalse(fail_bin["valid"])
            self.assertTrue(fail_bin["checked_with_binary"])
            self.assertIn("bad config", fail_bin["stderr"])

    def test_inspect_and_configure_radiance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "radiance.yaml"
            cfg_path.write_text(SAMPLE_YAML, encoding="utf-8")
            missing_bin = Path(tmp) / "radiance"

            with mock.patch("smoothllm.radiance._run_cmd", return_value=(0, "active", "")):
                info = inspect_radiance(config_path=cfg_path, binary_path=missing_bin)
            self.assertTrue(info["config_exists"])
            self.assertEqual(info["config"]["max-num-seqs"], 8)

            # Dry-run does not modify file
            dry = configure_radiance(
                kv_cache_dtype="bf16",
                max_num_seqs=4,
                dry_run=True,
                config_path=cfg_path,
                binary_path=missing_bin,
            )
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["config"]["kv-cache-dtype"], "bf16")
            self.assertEqual(parse_radiance_yaml(cfg_path.read_text(encoding="utf-8"))["kv-cache-dtype"], "i8")

            # Live write with restart=True
            with mock.patch("smoothllm.radiance._run_cmd", return_value=(0, "active", "")) as run_mock:
                res = configure_radiance(
                    kv_cache_dtype="bf16",
                    max_num_seqs=4,
                    max_model_len=65536,
                    tp=2,
                    restart=True,
                    dry_run=False,
                    config_path=cfg_path,
                    binary_path=missing_bin,
                )
            self.assertFalse(res["dry_run"])
            self.assertTrue(res["restarted"])
            self.assertEqual(parse_radiance_yaml(cfg_path.read_text(encoding="utf-8"))["max-model-len"], 65536)
            self.assertGreaterEqual(run_mock.call_count, 1)

    def test_parse_and_update_nested_models_radiance_yaml(self) -> None:
        nested = (
            "server:\n"
            "  host: 127.0.0.1\n"
            "  port: 8000\n"
            "\n"
            "models:\n"
            "  qwen4-iq6r:\n"
            "    model: /opt/bench/models/radiance/qwen4.rad\n"
            "    tp: 2\n"
            "    kv-cache-dtype: i8\n"
            "    max-model-len: 131072\n"
            "    max-num-seqs: 8\n"
        )
        parsed = parse_radiance_yaml(nested)
        self.assertEqual(parsed["host"], "127.0.0.1")
        self.assertEqual(parsed["port"], 8000)
        self.assertEqual(parsed["model_name"], "qwen4-iq6r")
        self.assertEqual(parsed["tp"], 2)
        self.assertEqual(parsed["kv-cache-dtype"], "i8")
        self.assertEqual(parsed["max-model-len"], 131072)
        self.assertEqual(parsed["max-num-seqs"], 8)

        updated = update_radiance_yaml(
            nested,
            {"kv-cache-dtype": "bf16", "max-num-seqs": 4, "prefix-cache-mib": 4096},
        )
        self.assertIn("    kv-cache-dtype: bf16", updated)
        self.assertIn("    max-num-seqs: 4", updated)
        self.assertIn("    prefix-cache-mib: 4096", updated)
        reparsed = parse_radiance_yaml(updated)
        self.assertEqual(reparsed["kv-cache-dtype"], "bf16")
        self.assertEqual(reparsed["max-num-seqs"], 4)
        self.assertEqual(reparsed["prefix-cache-mib"], 4096)
        self.assertEqual(reparsed["tp"], 2)

    def test_control_radiance_service(self) -> None:
        with self.assertRaises(ValueError):
            control_radiance_service("reboot")

        dry = control_radiance_service("restart", dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["command"], ["systemctl", "restart", "radiance.service"])


if __name__ == "__main__":
    unittest.main()
