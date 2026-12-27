"""End-to-end integration tests for first-class Smoothinfer runtime, Admin API, CLI, NPU diag, and OS wiring."""

from __future__ import annotations

import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from smoothllm.admin_api import AdminConfig, SmoothLLMAdminServer
from smoothllm.aimee_embedded import discover_smoothinfer, sync_embedded_models_json
from smoothllm.ctl_cli import main as ctl_main
from smoothllm.smoothinfer import (
    AIMEE_NATIVE_SMOOTHINFER_UNIT,
    SMOOTHINFER_SERVICE_UNIT,
    configure_smoothinfer,
    control_smoothinfer_service,
    discover_smoothinfer_installation,
    inspect_smoothinfer,
    probe_smoothinfer_devices,
)
from smoothllm.system import probe_gpus

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestFirstClassSmoothinferIntegration(unittest.TestCase):
    def test_first_class_runtime_discovery_live_banks_config_and_ordered_service_control(self) -> None:
        class _MockSmoothinferServer(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    body = b'{"status":"ok"}'
                elif self.path == "/v1/models":
                    body = json.dumps({"object": "list", "data": [{"id": "qwen4-35b-a3b"}]}).encode("utf-8")
                elif self.path == "/v1/native/banks":
                    body = json.dumps(
                        {"banks": [{"id": "aimee-slot0-abc", "slot": 0}, {"id": "aimee-slot1-def", "slot": 1}]}
                    ).encode("utf-8")
                elif self.path == "/v1/devices":
                    body = json.dumps(
                        {"devices": [{"id": "hip:0", "backend": "hip"}, {"id": "xdna:0", "backend": "xdna"}]}
                    ).encode("utf-8")
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = HTTPServer(("127.0.0.1", 0), _MockSmoothinferServer)
        live_port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                t = Path(tmp)
                si_bin = t / "bin/smoothinfer"
                si_bin.parent.mkdir(parents=True)
                si_bin.write_text(
                    '#!/bin/sh\n'
                    'if [ "$1" = "--version" ]; then echo "Smoothinfer 0.1.0"; exit 0; fi\n'
                    'echo \'{"version":"0.1.0","devices":[{"id":"cpu:0","backend":"cpu"}]}\'\n',
                    encoding="utf-8",
                )
                si_bin.chmod(0o755)
                bdir = t / "backends"
                bdir.mkdir()
                for so in ("libsi_hip.so", "libsi_vulkan.so", "libsi_xdna.so"):
                    (bdir / so).write_bytes(b"\x7fELF" + b"\x00" * 16)
                (bdir / "xdna_kernels/npu1").mkdir(parents=True)
                therock = t / "therock"
                therock.mkdir()

                cfg_path = t / "etc/smoothinfer.json"
                env_path = t / "etc/default/smoothinfer"

                inst = discover_smoothinfer_installation(binary_path=si_bin, backends_dir=bdir)
                self.assertTrue(inst["installed"])
                self.assertEqual(inst["version"], "Smoothinfer 0.1.0")
                self.assertIn("hip", inst["backends"])
                self.assertIn("xdna", inst["backends"])
                self.assertTrue(inst["xdna_kernels_present"])

                # Persist first-class Smoothinfer config & systemd EnvironmentFile
                res = configure_smoothinfer(
                    {
                        "model": "/var/lib/smoothllm/models/qwen4.gguf",
                        "alias": "qwen4-35b-a3b",
                        "port": live_port,
                        "kv_dtype": "nvfp4",
                        "devices_use": "hip:0,hip:1",
                        "tp": True,
                        "npu_hybrid": True,
                        "mtp": 3,
                    },
                    restart=False,
                    dry_run=False,
                    config_path=cfg_path,
                    env_path=env_path,
                    binary_path=si_bin,
                    backends_dir=bdir,
                    therock_root=therock,
                )
                self.assertTrue(res["ok"])
                self.assertTrue(cfg_path.is_file())
                self.assertTrue(env_path.is_file())
                env_txt = env_path.read_text(encoding="utf-8")
                self.assertIn("--kv-dtype nvfp4", env_txt)
                self.assertIn("--npu-hybrid", env_txt)
                self.assertIn("--unix-socket /run/smoothllm/smoothinfer.sock", env_txt)
                self.assertIn(f'ROCM_PATH="{therock}"', env_txt)

                # Live inspection reads /health, /v1/models, and 3-slot /v1/native/banks
                status = inspect_smoothinfer(
                    config_path=cfg_path,
                    binary_path=si_bin,
                    backends_dir=bdir,
                    probe_live=True,
                )
                self.assertTrue(status["live"]["healthy"])
                self.assertEqual(status["live"]["models"], ["qwen4-35b-a3b"])
                self.assertEqual(status["live"]["native_bank_count"], 2)

                # Device topology probe works over live HTTP and CLI fallback
                live_devs = probe_smoothinfer_devices(
                    binary_path=si_bin,
                    backends_dir=bdir,
                    live_port=live_port,
                )
                self.assertEqual(live_devs["source"], "live_http")
                self.assertEqual(len(live_devs["devices"]), 2)
                cli_devs = probe_smoothinfer_devices(binary_path=si_bin, backends_dir=bdir)
                self.assertEqual(cli_devs["source"], "cli")

                # Ordered service stop/restart drains aimee-native-smoothinfer BEFORE smoothinfer.service
                dry_restart = control_smoothinfer_service("restart", dry_run=True)
                self.assertEqual(
                    dry_restart["commands"],
                    [
                        ["systemctl", "stop", AIMEE_NATIVE_SMOOTHINFER_UNIT],
                        ["systemctl", "restart", SMOOTHINFER_SERVICE_UNIT],
                    ],
                )

                # Embedded Aimee discovers Smoothinfer from /etc/smoothllm/smoothinfer.json even offline
                offline_ep = discover_smoothinfer(config_path=cfg_path, probe_live=False)
                self.assertIsNotNone(offline_ep)
                assert offline_ep is not None
                self.assertEqual(offline_ep.source, "smoothinfer_json")
                self.assertEqual(offline_ep.default_model, "qwen4-35b-a3b")

                from smoothllm.aimee_embedded import discover_smooth_radiance
                rad_fallback = discover_smooth_radiance(radiance_config_path=t / "no-rad.yaml", probe_live=False)
                mjson = t / "models.json"
                sync_embedded_models_json(mjson, rad_fallback, smoothinfer_endpoint=offline_ep)
                mdoc = json.loads(mjson.read_text(encoding="utf-8"))
                # When Radiance is only default_fallback and Smoothinfer is configured, default_agent -> smoothinfer
                self.assertEqual(mdoc["default_agent"], "smoothinfer")
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2)

    def test_admin_api_and_ctl_cli_first_class_smoothinfer_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            si_bin = t / "bin/smoothinfer"
            si_bin.parent.mkdir(parents=True)
            si_bin.write_text(
                '#!/bin/sh\n'
                'if [ "$1" = "--version" ]; then echo "Smoothinfer 0.1.0"; exit 0; fi\n'
                'echo \'{"version":"0.1.0","devices":[{"id":"vulkan:0","backend":"vulkan"}]}\'\n',
                encoding="utf-8",
            )
            si_bin.chmod(0o755)
            bdir = t / "backends"
            bdir.mkdir()
            (bdir / "libsi_vulkan.so").write_bytes(b"\x7fELF" + b"\x00" * 16)

            cfg = AdminConfig(
                host="127.0.0.1",
                port=0,
                tuples_dir=REPO_ROOT / "tuples",
                benchmarks_dir=t / "bench",
                snapshots_dir=t / "snaps",
                auth_token="si-token",
                allow_mutations=True,
                state_db_path=t / "state.db",
                smoothinfer_config_path=t / "smoothinfer.json",
                smoothinfer_env_path=t / "smoothinfer.env",
                smoothinfer_binary_path=si_bin,
                smoothinfer_backends_dir=bdir,
            )
            srv = SmoothLLMAdminServer(cfg)
            port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                base = f"http://127.0.0.1:{port}"
                # CLI: smoothllm-ctl smoothinfer status / devices / service --dry-run
                for args, expected_key in (
                    (["--url", base, "--token", "si-token", "smoothinfer", "status"], "installed"),
                    (["--url", base, "--token", "si-token", "smoothinfer", "devices"], "devices"),
                    (["--url", base, "--token", "si-token", "smoothinfer", "service", "restart", "--dry-run"], "commands"),
                ):
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = ctl_main(args)
                    self.assertEqual(rc, 0, f"{args}: {buf.getvalue()}")
                    parsed = json.loads(buf.getvalue())
                    self.assertIn(expected_key, parsed)

                # API: POST /api/v1/smoothinfer/configure (dry-run + apply)
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                payload = json.dumps(
                    {
                        "model": "/var/lib/smoothllm/models/gemma4.gguf",
                        "alias": "gemma4-26b",
                        "kv_dtype": "nvfp4",
                        "restart": False,
                        "dry_run": False,
                    }
                ).encode("utf-8")
                conn.request(
                    "POST",
                    "/api/v1/smoothinfer/configure",
                    body=payload,
                    headers={"Authorization": "Bearer si-token", "Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 200, body)
                self.assertTrue(body["ok"])
                self.assertTrue((t / "smoothinfer.json").is_file())
                conn.close()

                # API: GET /api/v1/engines includes first-class smoothinfer summary
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/v1/engines", headers={"Authorization": "Bearer si-token"})
                resp = conn.getresponse()
                eng = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 200)
                self.assertIn("smoothinfer", eng)
                self.assertTrue(eng["smoothinfer"]["installed"])
                conn.close()
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=2)

    def test_system_probe_gpus_discovers_npu_accel_nodes_and_packaging_wiring(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dev/accel").mkdir(parents=True)
            (root / "dev/accel/accel0").write_text("", encoding="utf-8")
            gpus = probe_gpus(root=root)
            self.assertIn("accel_nodes", gpus)
            self.assertEqual(len(gpus["accel_nodes"]), 1)
            self.assertTrue(gpus["accel_nodes"][0]["path"].endswith("/dev/accel/accel0"))

        # Verify first-class Smoothinfer units, power.json sleep ordering, ISO, and SmoothGUI wiring
        si_unit = (REPO_ROOT / "packaging/systemd/smoothinfer.service").read_text(encoding="utf-8")
        self.assertIn("ExecStart=/usr/bin/smoothinfer $SMOOTHINFER_ARGS", si_unit)
        self.assertIn("OOMScoreAdjust=-300", si_unit)
        an_si_unit = (REPO_ROOT / "packaging/systemd/aimee-native-smoothinfer.service").read_text(encoding="utf-8")
        self.assertIn("BindsTo=smoothinfer.service", an_si_unit)
        self.assertIn("serve-smoothinfer", an_si_unit)
        self.assertIn("--listen 127.0.0.1:8001", an_si_unit)
        self.assertIn("--smoothinfer-url http://127.0.0.1:8000", an_si_unit)

        pwr = json.loads((REPO_ROOT / "packaging/power/power.json").read_text(encoding="utf-8"))
        stops = pwr["stop_services_before_sleep"]
        self.assertIn("aimee-native-smoothinfer.service", stops)
        self.assertIn("smoothinfer.service", stops)
        self.assertLess(stops.index("aimee-native-smoothinfer.service"), stops.index("smoothinfer.service"))
        self.assertIn(8000, pwr["watched_tcp_ports"])
        self.assertIn(8001, pwr["watched_tcp_ports"])

        post_install = (REPO_ROOT / "iso/post-install.sh").read_text(encoding="utf-8")
        self.assertIn("smoothllm-backend-smoothinfer", post_install)
        self.assertIn("smoothinfer.service", post_install)
        self.assertIn("aimee-native-smoothinfer.service", post_install)
        self.assertIn("aimee-embedded", post_install)

        dep_page = (REPO_ROOT / "ui-smoothgui/src/pages/DeploymentsPage.tsx").read_text(encoding="utf-8")
        self.assertIn('value="smoothinfer"', dep_page)
        self.assertIn('value="nvfp4"', dep_page)



    def test_tight_end_to_end_smoothinfer_aimee_native_embedded_and_gateway_uds(self) -> None:
        from smoothllm.aimee_embedded import configure_embedded_aimee
        from smoothllm.gateway import resolve_deployment_route
        from smoothllm.power import PowerConfig

        class _MockBridge(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    body = b'{"status":"ok","three_slot":true}'
                elif self.path == "/v1/models":
                    body = json.dumps({"object": "list", "data": [{"id": "qwen4-35b-a3b"}]}).encode("utf-8")
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        bridge_srv = HTTPServer(("127.0.0.1", 0), _MockBridge)
        bridge_port = bridge_srv.server_address[1]
        th = threading.Thread(target=bridge_srv.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                t = Path(tmp)
                cfg_path = t / "smoothinfer.json"
                env_path = t / "default/smoothinfer"
                an_env_path = t / "default/aimee-native-smoothinfer"

                # 1. configure_smoothinfer auto-generates bound aimee-native-smoothinfer env for supported models
                res = configure_smoothinfer(
                    {
                        "model": "/var/lib/smoothllm/models/qwen4-35b-a3b.gguf",
                        "alias": "qwen4-35b-a3b",
                        "port": 8000,
                        "kv_dtype": "nvfp4",
                        "aimee_native": {"enabled": True, "listen_port": bridge_port},
                    },
                    restart=False,
                    dry_run=False,
                    config_path=cfg_path,
                    env_path=env_path,
                    aimee_native_env_path=an_env_path,
                )
                self.assertTrue(res["ok"])
                self.assertIsNotNone(res["aimee_native_bridge"])
                self.assertTrue(an_env_path.is_file())
                an_txt = an_env_path.read_text(encoding="utf-8")
                self.assertIn("serve-smoothinfer", an_txt)
                self.assertIn("--smoothinfer-url http://127.0.0.1:8000", an_txt)
                self.assertIn(f"--listen 127.0.0.1:{bridge_port}", an_txt)
                self.assertIn("--ingest-conversations", an_txt)
                self.assertIn('AIMEE_NATIVE_INGEST_CONVERSATIONS="1"', an_txt)
                self.assertIn('AIMEE_EMBEDDED_SOCKET="/var/lib/aimee/aimee-http.sock"', an_txt)
                self.assertTrue(res["aimee_native_bridge"]["ingest_conversations"])

                # 2. Embedded Aimee auto-wires through the live 3-slot aimee-native bridge (:bridge_port)
                emb_home = t / "aimee-home"
                emb_env = t / "default/smoothllm-aimee-server"
                emb_res = configure_embedded_aimee(
                    aimee_home=emb_home,
                    env_file=emb_env,
                    radiance_config_path=t / "no-radiance.yaml",
                    smoothinfer_config_path=cfg_path,
                    proxy_secret_path=t / "proxy.secret",
                    nginx_proxy_conf_path=t / "nginx-secret.conf",
                    probe_live=True,
                    apply=True,
                )
                self.assertIsNotNone(emb_res["smoothinfer"])
                self.assertEqual(emb_res["smoothinfer"]["source"], "live_aimee_native_smoothinfer")
                self.assertEqual(emb_res["smoothinfer"]["port"], bridge_port)
                emb_env_txt = emb_env.read_text(encoding="utf-8")
                self.assertIn("AIMEE_DEFAULT_PROVIDER=smoothinfer", emb_env_txt)
                self.assertIn(f"AIMEE_LOCAL_LLM_URL=http://127.0.0.1:{bridge_port}/v1", emb_env_txt)
                # Loop prevention: background SYNTHESIS_ENDPOINT targets direct :8000, not :8001 bridge
                self.assertIn("SYNTHESIS_ENDPOINT=http://127.0.0.1:8000", emb_env_txt)
                pdoc = json.loads((emb_home / "smoothllm-provider.json").read_text(encoding="utf-8"))
                self.assertTrue(pdoc["smoothinfer"]["via_aimee_native"])
                self.assertTrue(pdoc["conversation_ingest"]["enabled"])
                self.assertEqual(pdoc["conversation_ingest"]["bridge_port"], bridge_port)
                self.assertEqual(pdoc["conversation_ingest"]["synthesis_direct_port"], 8000)
                mdoc = json.loads((emb_home / "models.json").read_text(encoding="utf-8"))
                self.assertEqual(mdoc["default_agent"], "smoothinfer")

                # 3. Gateway resolves unix_socket and replica_group from rendered_spec/config cleanly
                route = resolve_deployment_route(
                    {
                        "id": "dep-si-r",
                        "alias": "si-r",
                        "engine": "smoothinfer",
                        "config": {"listen_port": 8000, "aimee_native": {"enabled": False}},
                        "rendered_spec": {
                            "effective_config": {
                                "unix_socket": "/run/smoothllm/smoothinfer-dep-si-r.sock",
                                "replica_group": "si-pool",
                            }
                        },
                        "runtime": {"readiness": "ready"},
                    }
                )
                self.assertEqual(route["target_unix_socket"], "/run/smoothllm/smoothinfer-dep-si-r.sock")
                self.assertEqual(route["replica_group"], "si-pool")

                # 4. PowerConfig defaults include Smoothinfer bridge port & ordered sleep drain
                pwr_def = PowerConfig()
                self.assertIn(8000, pwr_def.watched_tcp_ports)
                self.assertIn(8001, pwr_def.watched_tcp_ports)
                self.assertLess(
                    pwr_def.stop_services_before_sleep.index("aimee-native-smoothinfer.service"),
                    pwr_def.stop_services_before_sleep.index("smoothinfer.service"),
                )

                # 5. SmoothGUI EnginesPage includes live Smoothinfer runtime panel
                eng_page = (REPO_ROOT / "ui-smoothgui/src/pages/EnginesPage.tsx").read_text(encoding="utf-8")
                self.assertIn("Smoothinfer Native Runtime", eng_page)
                self.assertIn("api.smoothinferService", eng_page)
                self.assertIn("native_bank_count", eng_page)
                self.assertIn("conversation_ingest", eng_page)
        finally:
            bridge_srv.shutdown()
            bridge_srv.server_close()
            th.join(timeout=2)


    def test_startup_and_run_ordered_bridge_restart_offline_8001_discovery_and_shader_caches(self) -> None:
        from smoothllm.aimee_embedded import configure_embedded_aimee, discover_aimee_native_smoothinfer
        from smoothllm.smoothinfer import build_smoothinfer_service_argv_and_env

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            cfg_path = t / "smoothinfer.json"
            env_path = t / "default/smoothinfer"
            an_env_path = t / "default/aimee-native-smoothinfer"

            # 1. Persistent shader caches are always emitted for smoothinfer under ProtectHome=yes
            _, si_env = build_smoothinfer_service_argv_and_env(
                {"model": "/var/lib/smoothllm/models/inkling-2-mini.gguf", "alias": "inkling-2-mini"}
            )
            self.assertEqual(si_env["XDG_CACHE_HOME"], "/var/lib/smoothllm/cache")
            self.assertEqual(si_env["MESA_SHADER_CACHE_DIR"], "/var/lib/smoothllm/cache/mesa")
            self.assertEqual(si_env["AMD_COMGR_CACHE_DIR"], "/var/lib/smoothllm/cache/comgr")
            self.assertEqual(si_env["CUDA_CACHE_PATH"], "/var/lib/smoothllm/cache/cuda")

            # 2. Configure Smoothinfer with Inkling 2 Mini (9th canonical model)
            res = configure_smoothinfer(
                {
                    "model": "/var/lib/smoothllm/models/inkling-2-mini.gguf",
                    "alias": "inkling-2-mini",
                    "port": 8000,
                },
                restart=False,
                dry_run=False,
                config_path=cfg_path,
                env_path=env_path,
                aimee_native_env_path=an_env_path,
            )
            self.assertTrue(an_env_path.is_file())
            self.assertEqual(res["config"]["aimee_native"]["adapter_id"], "inkling-2-mini")
            self.assertEqual(res["config"]["aimee_native"]["listen_port"], 8001)

            # 3. Restarting smoothinfer with bridge env present stops, restarts smoothinfer, AND starts bridge
            dry_restart = control_smoothinfer_service(
                "restart", dry_run=True, aimee_native_env_path=an_env_path
            )
            self.assertEqual(
                dry_restart["commands"],
                [
                    ["systemctl", "stop", AIMEE_NATIVE_SMOOTHINFER_UNIT],
                    ["systemctl", "restart", SMOOTHINFER_SERVICE_UNIT],
                    ["systemctl", "start", AIMEE_NATIVE_SMOOTHINFER_UNIT],
                ],
            )

            # 4. Boot-order-safe offline discovery wires Embedded Aimee to :8001 even before bridge starts
            offline_bridge = discover_aimee_native_smoothinfer(config_path=cfg_path, probe_live=False)
            self.assertIsNotNone(offline_bridge)
            assert offline_bridge is not None
            self.assertEqual(offline_bridge.port, 8001)
            self.assertEqual(offline_bridge.source, "smoothinfer_json_aimee_native")

            emb_home = t / "var-lib-aimee"
            emb_env = t / "default/smoothllm-aimee-server"
            emb_res = configure_embedded_aimee(
                aimee_home=emb_home,
                env_file=emb_env,
                radiance_config_path=t / "missing-radiance.yaml",
                smoothinfer_config_path=cfg_path,
                proxy_secret_path=t / "proxy.secret",
                nginx_proxy_conf_path=t / "nginx-secret.conf",
                native_root=t / "var-lib-smoothllm-aimee-native",
                probe_live=False,
                apply=True,
            )
            self.assertEqual(emb_res["smoothinfer"]["port"], 8001)
            self.assertTrue(emb_res["aimee_native_uds"]["configured"])
            self.assertEqual(
                emb_res["aimee_native_uds"]["endpoint"],
                f"unix:{emb_home / 'aimee-http.sock'}",
            )
            emb_env_txt = emb_env.read_text(encoding="utf-8")
            self.assertIn("AIMEE_DEFAULT_PROVIDER=smoothinfer", emb_env_txt)
            self.assertIn("AIMEE_LOCAL_LLM_URL=http://127.0.0.1:8001/v1", emb_env_txt)
            self.assertIn("SYNTHESIS_ENDPOINT=http://127.0.0.1:8000", emb_env_txt)
            mdoc = json.loads((emb_home / "models.json").read_text(encoding="utf-8"))
            self.assertEqual(mdoc["default_agent"], "smoothinfer")
            by_name = {m["name"]: m for m in mdoc["models"]}
            self.assertEqual(by_name["smoothinfer"]["endpoint"], "http://127.0.0.1:8001/v1")
            self.assertEqual(by_name["smoothinfer-direct"]["endpoint"], "http://127.0.0.1:8000/v1")


    def test_vram_reserve_listen_host_default_agent_upgrade_and_hip_packaging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            cfg_path = t / "smoothinfer.json"
            env_path = t / "default/smoothinfer"
            an_env_path = t / "default/aimee-native-smoothinfer"

            res = configure_smoothinfer(
                {
                    "model": "/opt/bench/models/NemoChonk-Nano-95B-A7B-Preview",
                    "alias": "nemochonk-nano-95b",
                    "host": "0.0.0.0",
                    "port": 8000,
                    "kv_dtype": "f16",
                    "max_seq_len": 65536,
                    "max_kv_slots": 3,
                    "vram_reserve_mib": 1280,
                    "aimee_native": {
                        "enabled": True,
                        "listen_host": "0.0.0.0",
                        "ingest_conversations": True,
                    },
                },
                restart=False,
                dry_run=False,
                config_path=cfg_path,
                env_path=env_path,
                aimee_native_env_path=an_env_path,
                therock_root=t / "no-therock",
            )
            self.assertTrue(res["ok"])
            self.assertIn('SI_VRAM_RESERVE_MIB="1280"', env_path.read_text(encoding="utf-8"))
            an_txt = an_env_path.read_text(encoding="utf-8")
            self.assertIn("--listen 0.0.0.0:8001", an_txt)
            self.assertEqual(res["aimee_native_bridge"]["health_url"], "http://127.0.0.1:8001/health")

            with self.assertRaises(ValueError):
                configure_smoothinfer(
                    {"model": "/m.gguf", "vram_reserve_mib": -1},
                    restart=False,
                    dry_run=True,
                )
            with self.assertRaises(ValueError):
                configure_smoothinfer(
                    {"model": "/m.gguf", "alias": "nemochonk-nano-95b", "aimee_native": {"listen_host": "bad host"}},
                    restart=False,
                    dry_run=True,
                )

            from smoothllm.aimee_embedded import RadianceEndpointInfo, sync_embedded_models_json

            rad = RadianceEndpointInfo("127.0.0.1", 8000, "http://127.0.0.1:8000/v1", "nemochonk-nano-95b", ("nemochonk-nano-95b",), "live_v1_models")
            si = RadianceEndpointInfo("127.0.0.1", 8001, "http://127.0.0.1:8001/v1", "nemochonk-nano-95b", ("nemochonk-nano-95b",), "live_aimee_native_smoothinfer")

            models_stock = t / "models-stock.json"
            models_stock.write_text(json.dumps({"default_agent": "smooth-radiance", "providers": [], "models": []}), encoding="utf-8")
            sync_embedded_models_json(models_stock, rad, smoothinfer_endpoint=si, smoothinfer_direct_endpoint=rad, prefer_smoothinfer=True)
            self.assertEqual(json.loads(models_stock.read_text(encoding="utf-8"))["default_agent"], "smoothinfer")

            models_custom = t / "models-custom.json"
            models_custom.write_text(json.dumps({"default_agent": "my-custom-agent", "providers": [], "models": []}), encoding="utf-8")
            sync_embedded_models_json(models_custom, rad, smoothinfer_endpoint=si, smoothinfer_direct_endpoint=rad, prefer_smoothinfer=True)
            self.assertEqual(json.loads(models_custom.read_text(encoding="utf-8"))["default_agent"], "my-custom-agent")

        manifest = json.loads((REPO_ROOT / "packaging/backends/smoothinfer.json").read_text(encoding="utf-8"))
        hip_pkg = next(p for p in manifest["packages"] if p["name"] == "smoothllm-backend-smoothinfer-hip")
        self.assertIn("amdrocm-runtime10.2 | smoothllm-rocm-therock", hip_pkg["depends"])
        rel_wf = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("build-smoothinfer-hip:", rel_wf)
        self.assertIn("backend-debs-smoothinfer-hip", rel_wf)


if __name__ == "__main__":
    unittest.main()
