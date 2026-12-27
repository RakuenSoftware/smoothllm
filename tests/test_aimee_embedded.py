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
            self.assertIn("AIMEE_MEMORY_ACCOUNTS=aimee,admin,smoothllm-aimee-native", env_text)
            self.assertIn("AIMEE_MEMORY_TYPED_FACTS=off", env_text)
            self.assertIn("SYNTHESIS_ENDPOINT=http://127.0.0.1:8000", env_text)
            self.assertIn("SYNTHESIS_MODEL=qwen4-35b-a3b", env_text)

            # Custom operator aimee.yaml (without managed header), extra AIMEE_MEMORY_ACCOUNTS, and extra models are preserved
            env_file.write_text(
                env_file.read_text(encoding="utf-8").replace(
                    "AIMEE_MEMORY_ACCOUNTS=aimee,admin,smoothllm-aimee-native",
                    "AIMEE_MEMORY_ACCOUNTS=alice,aimee",
                ),
                encoding="utf-8",
            )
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
            self.assertIn("AIMEE_MEMORY_ACCOUNTS=aimee,admin,smoothllm-aimee-native,alice", env_file.read_text(encoding="utf-8"))

    def test_systemd_unit_and_packaging_no_dpkg_overlap(self) -> None:
        unit = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-server.service").read_text(encoding="utf-8")
        self.assertIn("After=network-online.target postgresql.service radiance.service", unit)
        self.assertIn("ExecStartPre=-/usr/bin/smoothllm-aimee-configure --apply", unit)
        self.assertIn("ExecStart=/usr/bin/aimee-embedded-entrypoint", unit)
        self.assertIn("AIMEE_MODULES_DIR=/usr/libexec/aimee-modules", unit)
        self.assertIn("AIMEE_WEB_TRUSTED_PROXY_SECRET_FILE=/etc/smoothllm/aimee-proxy.secret", unit)
        self.assertIn("AIMEE_MEMORY_PROVISION=on", unit)
        self.assertIn("AIMEE_MEMORY_ACCOUNTS=aimee,admin,smoothllm-aimee-native", unit)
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



    def test_discover_smoothinfer_sync_models_and_preserve_runtime_tuning_overrides(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from smoothllm.aimee_embedded import discover_smoothinfer, sync_embedded_models_json

        class _MockSI(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/v1/models":
                    body = json.dumps({"object": "list", "data": [{"id": "gemma4-26b-nvfp4"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

        srv = HTTPServer(("127.0.0.1", 0), _MockSI)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            si = discover_smoothinfer(port=port, probe_live=True)
            self.assertIsNotNone(si)
            assert si is not None
            self.assertEqual(si.default_model, "gemma4-26b-nvfp4")
            self.assertEqual(si.source, "live_smoothinfer_v1_models")

            with tempfile.TemporaryDirectory() as tmp:
                t = Path(tmp)
                rad_ep = discover_smooth_radiance(radiance_config_path=t / "missing.yaml", probe_live=False)
                models_json = t / "models.json"
                changed = sync_embedded_models_json(models_json, rad_ep, smoothinfer_endpoint=si)
                self.assertTrue(changed)
                doc = json.loads(models_json.read_text(encoding="utf-8"))
                prov_names = {p["name"] for p in doc["providers"]}
                model_names = {m["name"] for m in doc["models"]}
                self.assertIn("smooth-radiance", prov_names)
                self.assertIn("smoothinfer", prov_names)
                self.assertIn("smoothinfer", model_names)

                # Default Go/allocator runtime tuning applied without clobbering operator overrides
                env_file = t / "smoothllm-aimee-server"
                env_file.write_text("GOGC=100\n", encoding="utf-8")
                configure_embedded_aimee(
                    aimee_home=t / "aimee",
                    env_file=env_file,
                    radiance_config_path=t / "missing.yaml",
                    proxy_secret_path=t / "proxy.secret",
                    nginx_proxy_conf_path=t / "nginx-secret.conf",
                    probe_live=False,
                    apply=True,
                )
                env_txt = env_file.read_text(encoding="utf-8")
                self.assertIn("GOGC=100", env_txt)
                self.assertNotIn("GOGC=200", env_txt)
                self.assertIn("GOMEMLIMIT=1GiB", env_txt)
                self.assertIn("MALLOC_ARENA_MAX=2", env_txt)
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2)


    def test_embedded_postgres_tuning_socket_barrier_dual_ports_and_iso_hooks(self) -> None:
        from unittest import mock
        from smoothllm.aimee_embedded import (
            RadianceEndpointInfo,
            _wait_for_socket,
            ensure_embedded_postgres_tuning,
            sync_embedded_models_json,
        )

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # 1. PostgreSQL drop-in atomic write + idempotency
            pg_conf_d = t / "etc-postgresql" / "18" / "main" / "conf.d"
            pg_conf_d.mkdir(parents=True)
            r1 = ensure_embedded_postgres_tuning(pg_root=t / "etc-postgresql", reload_service=False)
            self.assertTrue(r1["applied"])
            dropin = pg_conf_d / "90-smoothllm-aimee.conf"
            self.assertTrue(dropin.is_file())
            txt = dropin.read_text(encoding="utf-8")
            self.assertIn("shared_buffers = 512MB", txt)
            self.assertIn("random_page_cost = 1.1", txt)
            self.assertIn("jit = off", txt)
            self.assertIn("synchronous_commit = on", txt)
            # Second call is a no-op
            r2 = ensure_embedded_postgres_tuning(pg_root=t / "etc-postgresql", reload_service=False)
            self.assertFalse(r2["applied"])

            # 2. _wait_for_socket handles both ready socket and early-exited process
            sock_marker = t / "aimee.sock"
            sock_marker.write_text("", encoding="utf-8")
            alive_proc = mock.Mock()
            alive_proc.poll.return_value = None
            self.assertTrue(_wait_for_socket(sock_marker, alive_proc, timeout_s=0.2))

            dead_proc = mock.Mock()
            dead_proc.poll.return_value = 1
            self.assertFalse(_wait_for_socket(t / "missing.sock", dead_proc, timeout_s=0.2))

            # 3. Dual registration: :8001 aimee-native bridge ('smoothinfer') + :8000 direct ('smoothinfer-direct')
            rad_ep = discover_smooth_radiance(radiance_config_path=t / "missing.yaml", probe_live=False)
            bridge_ep = RadianceEndpointInfo(
                host="127.0.0.1",
                port=8001,
                base_url="http://127.0.0.1:8001/v1",
                default_model="gemma4-26b",
                models=("gemma4-26b",),
                source="live_aimee_native_smoothinfer",
            )
            direct_ep = RadianceEndpointInfo(
                host="127.0.0.1",
                port=8000,
                base_url="http://127.0.0.1:8000/v1",
                default_model="gemma4-26b",
                models=("gemma4-26b",),
                source="live_smoothinfer_v1_models",
            )
            models_json = t / "models.json"
            sync_embedded_models_json(
                models_json,
                rad_ep,
                smoothinfer_endpoint=bridge_ep,
                smoothinfer_direct_endpoint=direct_ep,
            )
            doc = json.loads(models_json.read_text(encoding="utf-8"))
            self.assertEqual(doc["default_agent"], "smoothinfer")
            provs = {p["name"]: p["endpoint"] for p in doc["providers"]}
            self.assertEqual(provs["smoothinfer"], "http://127.0.0.1:8001/v1")
            self.assertEqual(provs["smoothinfer-direct"], "http://127.0.0.1:8000/v1")

        # 4. ISO default install enables postgresql.service and pre-configures Embedded Aimee
        for rel in ("iso/post-install.sh", "iso/hooks/configure.sh"):
            script_txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("postgresql.service", script_txt, rel)
            self.assertIn("smoothllm-aimee-configure --apply --no-probe", script_txt, rel)

    def test_bridge_policy_and_gateway_forward_8001_conversation_ingest_headers(self) -> None:
        from smoothllm.aimee import AimeeNativePolicy, build_aimee_native_bridge_spec
        from smoothllm.gateway import _AIMEE_FORWARD_HEADERS

        default_policy = AimeeNativePolicy.from_dict({}, default_enabled=True)
        self.assertTrue(default_policy.ingest_conversations)
        spec_on = build_aimee_native_bridge_spec(
            deployment_id="dep-si",
            engine_id="smoothinfer",
            adapter_id="qwen4-35b-a3b",
            upstream_port=8000,
            policy=default_policy,
        )
        self.assertTrue(spec_on["ingest_conversations"])
        self.assertIn("--ingest-conversations", spec_on["argv"])
        self.assertEqual(spec_on["env"]["AIMEE_NATIVE_INGEST_CONVERSATIONS"], "1")

        off_policy = AimeeNativePolicy.from_dict({"ingest_conversations": False}, default_enabled=True)
        spec_off = build_aimee_native_bridge_spec(
            deployment_id="dep-si",
            engine_id="smoothinfer",
            adapter_id="qwen4-35b-a3b",
            upstream_port=8000,
            policy=off_policy,
        )
        self.assertFalse(spec_off["ingest_conversations"])
        self.assertNotIn("--ingest-conversations", spec_off["argv"])
        self.assertEqual(spec_off["env"]["AIMEE_NATIVE_INGEST_CONVERSATIONS"], "0")

        for hdr in ("X-Aimee-Session", "X-SmoothLLM-Session", "X-Aimee-Ingest", "X-SmoothLLM-Skip-Ingest"):
            self.assertIn(hdr, _AIMEE_FORWARD_HEADERS)


    def test_embedded_uds_native_auto_config_preserves_remote_mtls_and_wires_local_unix(self) -> None:
        from smoothllm.aimee_embedded import (
            ensure_aimee_native_embedded_uds_config,
            resolve_aimee_server_binary,
        )

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            native_root = t / "aimee-native"
            profile_dir = t / "aimee-client"
            sock = t / "aimee/aimee-http.sock"

            # 1. Local appliance default writes unix:<sock> config.json cleanly
            r1 = ensure_aimee_native_embedded_uds_config(
                native_root=native_root,
                socket_path=sock,
                profile_dir=profile_dir,
            )
            self.assertTrue(r1["configured"])
            self.assertTrue(r1["changed"])
            self.assertEqual(r1["transport"], "unix")
            cfg_doc = json.loads((native_root / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg_doc["endpoint"], f"unix:{sock}")
            self.assertIsNone(cfg_doc["client_identity"])

            # Idempotent second call reports changed=False
            r2 = ensure_aimee_native_embedded_uds_config(
                native_root=native_root,
                socket_path=sock,
                profile_dir=profile_dir,
            )
            self.assertFalse(r2["changed"])

            # 2. Explicit remote mTLS enrollment is never clobbered
            profile_dir.mkdir(parents=True)
            (profile_dir / "remote.conf").write_text("https://aimee.example.internal:8743\ntok\n", encoding="utf-8")
            r3 = ensure_aimee_native_embedded_uds_config(
                native_root=native_root,
                socket_path=sock,
                profile_dir=profile_dir,
            )
            self.assertFalse(r3["configured"])
            self.assertEqual(r3["transport"], "mtls")

            # 3. Single-binary aimee-embedded takes precedence over legacy aimee-server
            emb_bin = t / "bin/aimee-embedded"
            srv_bin = t / "bin/aimee-server"
            emb_bin.parent.mkdir(parents=True)
            srv_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            self.assertEqual(resolve_aimee_server_binary(embedded_bin=emb_bin, server_bin=srv_bin), srv_bin)
            emb_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            self.assertEqual(resolve_aimee_server_binary(embedded_bin=emb_bin, server_bin=srv_bin), emb_bin)

        # 4. Postinst, systemd units, and ISO hooks enforce 0710 / group aimee / local UDS
        postinst = (REPO_ROOT / "debian/smoothllm-tools.postinst").read_text(encoding="utf-8")
        self.assertIn("install -d -m 0710 -o aimee -g aimee /var/lib/aimee", postinst)
        self.assertIn("usermod -aG aimee smoothllm-aimee-native", postinst)

        an_si = (REPO_ROOT / "packaging/systemd/aimee-native-smoothinfer.service").read_text(encoding="utf-8")
        self.assertIn("SupplementaryGroups=aimee", an_si)
        self.assertIn("Environment=AIMEE_EMBEDDED_SOCKET=/var/lib/aimee/aimee-http.sock", an_si)
        self.assertIn("--root /var/lib/smoothllm/aimee-native", an_si)
        self.assertIn("-/var/lib/aimee", an_si)

        an_tpl = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-native@.service").read_text(encoding="utf-8")
        self.assertIn("SupplementaryGroups=aimee", an_tpl)
        self.assertIn("Environment=AIMEE_EMBEDDED_SOCKET=/var/lib/aimee/aimee-http.sock", an_tpl)
        self.assertIn("--root /var/lib/smoothllm/aimee-native", an_tpl)

        srv_unit = (REPO_ROOT / "packaging/systemd/smoothllm-aimee-server.service").read_text(encoding="utf-8")
        self.assertIn("AIMEE_EMBEDDED_SOCKET=/var/lib/aimee/aimee-http.sock", srv_unit)
        self.assertIn("AIMEE_EMBEDDED_AUTO_CONFIGURE=off", srv_unit)
        self.assertIn("ExecStartPost=", srv_unit)


if __name__ == "__main__":
    unittest.main()
