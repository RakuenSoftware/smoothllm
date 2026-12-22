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
            proxy_secret = t / "etc-smoothllm" / "aimee-proxy.secret"
            nginx_proxy_conf = t / "etc-smoothllm" / "nginx-aimee-proxy-secret.conf"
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
                proxy_secret_path=proxy_secret,
                nginx_proxy_conf_path=nginx_proxy_conf,
                probe_live=False,
                apply=True,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["applied"])
            self.assertTrue(res["yaml_written"])
            self.assertTrue(proxy_secret.is_file())
            self.assertTrue(nginx_proxy_conf.is_file())
            secret_val = proxy_secret.read_text(encoding="utf-8").strip()
            self.assertGreaterEqual(len(secret_val), 64)
            self.assertIn(f'proxy_set_header X-Aimee-Proxy-Secret "{secret_val}";', nginx_proxy_conf.read_text(encoding="utf-8"))

            yaml_text = (aimee_home / "aimee.yaml").read_text(encoding="utf-8")
            self.assertIn("http_port: 8740", yaml_text)
            self.assertIn("enabled: false", yaml_text)
            self.assertNotIn("deployment_profile:", yaml_text)
            self.assertNotIn("providers:", yaml_text)

            models_doc = json.loads((aimee_home / "models.json").read_text(encoding="utf-8"))
            self.assertEqual(models_doc["default_agent"], "smooth-radiance")
            self.assertEqual(len(models_doc["providers"]), 1)
            self.assertEqual(models_doc["providers"][0]["endpoint"], "http://127.0.0.1:8000/v1")
            self.assertEqual(len(models_doc["models"]), 1)
            self.assertEqual(models_doc["models"][0]["model"], "qwen4-35b-a3b")
            self.assertEqual(models_doc["models"][0]["timeout_ms"], 900000)

            provider_doc = json.loads((aimee_home / "smoothllm-provider.json").read_text(encoding="utf-8"))
            self.assertEqual(provider_doc["deployment_profile"], "embedded")
            self.assertEqual(provider_doc["web_base_path"], "/aimee-app")
            self.assertEqual(provider_doc["trusted_proxy_user_header"], "X-Aimee-Forwarded-User")
            self.assertEqual(provider_doc["memory_provision"], "on")
            self.assertEqual(provider_doc["radiance"]["default_model"], "qwen4-35b-a3b")

            env_text = env_file.read_text(encoding="utf-8")
            self.assertIn("AIMEE_UPSTREAM_URL=https://aimee.example.internal:8743", env_text)
            self.assertIn("AIMEE_LOCAL_LLM_MODEL=qwen4-35b-a3b", env_text)
            self.assertIn("AIMEE_LOCAL_LLM_URL=http://127.0.0.1:8000/v1", env_text)
            self.assertIn("AIMEE_DEFAULT_PROVIDER=smooth-radiance", env_text)
            self.assertIn(f"AIMEE_WEB_TRUSTED_PROXY_SECRET_FILE={proxy_secret}", env_text)
            self.assertIn("AIMEE_MEMORY_PROVISION=on", env_text)
            self.assertIn("AIMEE_MEMORY_TYPED_FACTS=off", env_text)
            self.assertIn("SYNTHESIS_ENDPOINT=http://127.0.0.1:8000", env_text)
            self.assertIn("SYNTHESIS_MODEL=qwen4-35b-a3b", env_text)

            # Custom operator aimee.yaml (without managed header) and extra models are preserved
            (aimee_home / "aimee.yaml").write_text("# custom operator config\naimee:\n  api:\n    http_port: 8740\n", encoding="utf-8")
            models_doc["default_agent"] = "custom-op"
            models_doc["models"].append({"name": "custom-op", "model": "my-model", "endpoint": "https://example.invalid/v1"})
            (aimee_home / "models.json").write_text(json.dumps(models_doc, indent=2) + "\n", encoding="utf-8")
            res2 = configure_embedded_aimee(
                aimee_home=aimee_home,
                env_file=env_file,
                radiance_config_path=cfg,
                proxy_secret_path=proxy_secret,
                nginx_proxy_conf_path=nginx_proxy_conf,
                probe_live=False,
                apply=True,
            )
            self.assertFalse(res2["yaml_written"])
            self.assertEqual(proxy_secret.read_text(encoding="utf-8").strip(), secret_val)
            self.assertIn("# custom operator config", (aimee_home / "aimee.yaml").read_text(encoding="utf-8"))
            models_doc2 = json.loads((aimee_home / "models.json").read_text(encoding="utf-8"))
            self.assertEqual(models_doc2["default_agent"], "custom-op")
            self.assertEqual({m["name"] for m in models_doc2["models"]}, {"smooth-radiance", "custom-op"})

    def test_systemd_unit_and_packaging_no_dpkg_overlap(self) -> None:
        unit = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-server.service").read_text(encoding="utf-8")
        self.assertIn("After=network-online.target postgresql.service radiance.service", unit)
        self.assertIn("ExecStartPre=-/usr/bin/smoothllm-aimee-configure --apply", unit)
        self.assertIn("ExecStart=/usr/bin/aimee-embedded-entrypoint", unit)
        self.assertIn("AIMEE_MODULES_DIR=/usr/libexec/aimee-modules", unit)
        self.assertIn("AIMEE_WEB_TRUSTED_PROXY_SECRET_FILE=/etc/smoothllm/aimee-proxy.secret", unit)
        self.assertIn("AIMEE_MEMORY_PROVISION=on", unit)
        self.assertIn("RuntimeDirectoryMode=0755", unit)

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

    def test_proxy_verify_endpoint_forwards_authenticated_user_and_rejects_unauthenticated(self) -> None:
        import http.client
        import threading
        from smoothllm.admin_api import AdminConfig, SmoothLLMAdminServer

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            srv = SmoothLLMAdminServer(
                AdminConfig(
                    host="127.0.0.1",
                    port=0,
                    state_db_path=t / "state.db",
                )
            )
            srv.auth.create_or_update_user("virant", "VeryStrongPass!123", role="admin")
            raw_session, _ = srv.auth.login("virant", "VeryStrongPass!123")
            port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                # Unauthenticated -> 401
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/v1/auth/proxy-verify")
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 401)
                conn.close()

                # Valid SmoothLLM session cookie -> 204 + X-Auth-User + X-Auth-Role
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "GET",
                    "/api/v1/auth/proxy-verify",
                    headers={"Cookie": f"smoothllm_session={raw_session}"},
                )
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 204)
                self.assertEqual(resp.getheader("X-Auth-User"), "virant")
                self.assertEqual(resp.getheader("X-Auth-Role"), "admin")
                conn.close()
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
