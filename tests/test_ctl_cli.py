"""Tests for smoothllm-ctl headless management CLI parity (ADR-0001)."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

from smoothllm.admin_api import AdminConfig, create_server
from smoothllm.ctl_cli import main as ctl_main


class TestSmoothLLMCtlCLI(unittest.TestCase):
    def test_ctl_cli_health_engines_models_gateway_and_aimee(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            srv = create_server(
                AdminConfig(
                    host="127.0.0.1",
                    port=0,
                    state_db_path=root / "state.db",
                    models_root=root / "models",
                    artifacts_root=root / "artifacts",
                    benchmarks_dir=root / "benchmarks",
                    auth_token="cli-secret",
                    allow_mutations=True,
                )
            )
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{srv.server_address[1]}"
            try:
                for argv, expected_key in (
                    (["--url", url, "--token", "cli-secret", "health"], "status"),
                    (["--url", url, "--token", "cli-secret", "engines"], "engines"),
                    (["--url", url, "--token", "cli-secret", "models", "list"], "models"),
                    (["--url", url, "--token", "cli-secret", "deployments", "list"], "deployments"),
                    (["--url", url, "--token", "cli-secret", "gateway", "routes"], "routes"),
                    (["--url", url, "--token", "cli-secret", "aimee", "status"], "supported_models"),
                ):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        rc = ctl_main(argv)
                    self.assertEqual(rc, 0, msg=f"argv={argv} out={buf.getvalue()}")
                    data = json.loads(buf.getvalue())
                    self.assertIn(expected_key, data)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
