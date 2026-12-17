"""Integration tests for smoothllm-admin local HTTP API."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from smoothllm.admin_api import AdminConfig, create_server

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestAdminAPI(unittest.TestCase):
    def _request(
        self,
        url: str,
        method: str = "GET",
        token: str | None = None,
        body: dict | None = None,
    ) -> tuple[int, dict]:
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8"))
            finally:
                exc.close()

    def test_endpoints_auth_and_read_only_mutation_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bench_dir = Path(tmp) / "benchmarks"
            bench_dir.mkdir()
            (bench_dir / "sample.json").write_text(
                json.dumps(
                    {
                        "timestamp_utc": "2026-12-08T12:00:00+00:00",
                        "host_idle": True,
                        "system": {"kernel": {"release": "7.2.15-87-smoothkernel"}},
                        "model": {"sha256": "deadbeef"},
                        "results": [{"test": "pp512", "avg_ts": 1000.0}],
                    }
                ),
                encoding="utf-8",
            )
            (bench_dir / "serve.json").write_text(
                json.dumps(
                    {
                        "timestamp_utc": "2026-12-10T17:39:38+00:00",
                        "model": "qwen4-iq6r",
                        "summary": {"requests_total": 8, "requests_ok": 8},
                    }
                ),
                encoding="utf-8",
            )

            cfg = AdminConfig(
                host="127.0.0.1",
                port=0,
                tuples_dir=REPO_ROOT / "tuples",
                benchmarks_dir=bench_dir,
                profile_dirs=(REPO_ROOT / "packaging/tuned/profiles",),
                auth_token="secret-token",
                allow_mutations=False,
            )
            server = create_server(cfg)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                # Health is unauthenticated
                status, data = self._request(f"{base}/api/v1/health")
                self.assertEqual(status, 200)
                self.assertEqual(data["status"], "ok")
                self.assertFalse(data["mutations_enabled"])

                # Auth enforcement
                status, _ = self._request(f"{base}/api/v1/diagnostics")
                self.assertEqual(status, 401)
                status, _ = self._request(f"{base}/api/v1/diagnostics", token="wrong")
                self.assertEqual(status, 403)

                # Authenticated read endpoints
                status, diag = self._request(f"{base}/api/v1/diagnostics", token="secret-token")
                self.assertEqual(status, 200)
                self.assertIn("kernel", diag)

                status, manifest = self._request(f"{base}/api/v1/manifest", token="secret-token")
                self.assertEqual(status, 200)
                self.assertEqual(len(manifest["manifest_sha256"]), 64)

                status, topo = self._request(f"{base}/api/v1/topology", token="secret-token")
                self.assertEqual(status, 200)
                self.assertIn("gpus", topo)
                self.assertIn("nvme_devices", topo)

                status, apt = self._request(f"{base}/api/v1/apt", token="secret-token")
                self.assertEqual(status, 200)
                self.assertIn("healthy", apt)

                status, pwr = self._request(f"{base}/api/v1/power", token="secret-token")
                self.assertEqual(status, 200)
                self.assertIn("wol_ready", pwr)
                self.assertIn("config", pwr)
                self.assertIn("sleep_daemon", pwr)
                self.assertIn("sleep_eligibility", pwr)

                status, net = self._request(f"{base}/api/v1/network", token="secret-token")
                self.assertEqual(status, 200)
                self.assertIn("interfaces", net)

                status, rad = self._request(f"{base}/api/v1/radiance", token="secret-token")
                self.assertEqual(status, 200)
                self.assertIn("service", rad)
                self.assertIn("config", rad)

                status, tuples = self._request(f"{base}/api/v1/tuples", token="secret-token")
                self.assertEqual(status, 200)
                tuple_ids = {t["tuple_id"] for t in tuples["tuples"]}
                self.assertIn("smoothllm-0.1-gfx1100-candidate", tuple_ids)
                self.assertIn("smoothllm-0.1-cpu-vulkan-candidate", tuple_ids)
                self.assertIn("smoothllm-0.3-rtx5080-cuda-candidate", tuple_ids)

                status, rec = self._request(f"{base}/api/v1/tuples/recommend", token="secret-token")
                self.assertEqual(status, 200)
                self.assertIn("recommended_tuples", rec)

                status, verify = self._request(
                    f"{base}/api/v1/tuples/smoothllm-0.1-gfx1100-candidate/verify",
                    token="secret-token",
                )
                self.assertEqual(status, 200)
                self.assertIn("checks", verify)

                status, gate = self._request(
                    f"{base}/api/v1/tuples/smoothllm-0.1-gfx1100-candidate/gate",
                    token="secret-token",
                )
                self.assertEqual(status, 200)
                self.assertIn("checks", gate)
                self.assertIn("summary", gate)

                status, rb = self._request(f"{base}/api/v1/rollback", token="secret-token")
                self.assertEqual(status, 200)
                self.assertIn("current_kernel", rb)

                status, rb_plan = self._request(f"{base}/api/v1/rollback/plan", token="secret-token")
                self.assertEqual(status, 200)
                self.assertIn("commands", rb_plan)

                status, profs = self._request(f"{base}/api/v1/profiles", token="secret-token")
                self.assertEqual(status, 200)
                self.assertEqual(len(profs["profiles"]), 3)

                status, benches = self._request(f"{base}/api/v1/benchmarks", token="secret-token")
                self.assertEqual(status, 200)
                self.assertEqual(len(benches["benchmarks"]), 2)
                serve_entry = next(b for b in benches["benchmarks"] if b["file"] == "serve.json")
                self.assertEqual(serve_entry["model"], "qwen4-iq6r")
                self.assertEqual(serve_entry["result_count"], 8)

                status, bench_detail = self._request(
                    f"{base}/api/v1/benchmarks/sample.json", token="secret-token"
                )
                self.assertEqual(status, 200)
                self.assertEqual(bench_detail["model"]["sha256"], "deadbeef")

                status, _ = self._request(
                    f"{base}/api/v1/benchmarks/..%2Fsecret.json", token="secret-token"
                )
                self.assertIn(status, (400, 404))

                # Verify OpenAPI spec parses cleanly and lists all core paths
                openapi = json.loads(
                    (REPO_ROOT / "docs/ADMIN-API.openapi.json").read_text(encoding="utf-8")
                )
                self.assertEqual(openapi["openapi"], "3.1.0")
                for expected_path in (
                    "/api/v1/health",
                    "/api/v1/diagnostics",
                    "/api/v1/manifest",
                    "/api/v1/topology",
                    "/api/v1/inventory",
                    "/api/v1/apt",
                    "/api/v1/network",
                    "/api/v1/network/configure",
                    "/api/v1/radiance",
                    "/api/v1/radiance/configure",
                    "/api/v1/radiance/service",
                    "/api/v1/power",
                    "/api/v1/power/config",
                    "/api/v1/power/sleep-daemon",
                    "/api/v1/power/enable-wol",
                    "/api/v1/tuples",
                    "/api/v1/tuples/recommend",
                    "/api/v1/tuples/{tuple_id}/gate",
                    "/api/v1/rollback",
                    "/api/v1/rollback/plan",
                    "/api/v1/profiles",
                    "/api/v1/benchmarks",
                    "/api/v1/benchmarks/{filename}",
                ):
                    self.assertIn(expected_path, openapi["paths"])

                # Mutations blocked when allow_mutations=False
                for mut_path, mut_body in (
                    ("/api/v1/profiles/select", {"profile": "smoothllm-general", "dry_run": True}),
                    ("/api/v1/power/enable-wol", {"dry_run": True}),
                    ("/api/v1/power/config", {"idle_timeout_s": 600, "dry_run": True}),
                    ("/api/v1/power/sleep-daemon", {"enabled": True, "dry_run": True}),
                    ("/api/v1/network/configure", {"interface": "net1", "mode": "dhcp", "dry_run": True}),
                    ("/api/v1/radiance/configure", {"kv_cache_dtype": "i8", "dry_run": True}),
                    ("/api/v1/radiance/service", {"action": "restart", "dry_run": True}),
                ):
                    status, err = self._request(
                        f"{base}{mut_path}",
                        method="POST",
                        token="secret-token",
                        body=mut_body,
                    )
                    self.assertEqual(status, 403, msg=f"expected 403 for {mut_path}")
                    self.assertIn("mutation disabled", err["error"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_inventory_uses_configured_root_and_auth_in_read_only_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meminfo = root / "proc/meminfo"
            meminfo.parent.mkdir()
            meminfo.write_text("MemTotal: 1048576 kB\n", encoding="utf-8")
            server = create_server(AdminConfig(port=0, auth_token="inventory-token", system_root=root))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_address[1]}/api/v1/inventory"
            try:
                self.assertEqual(self._request(url)[0], 401)
                self.assertEqual(self._request(url, token="wrong")[0], 403)
                status, snapshot = self._request(url, token="inventory-token")
                self.assertEqual(status, 200)
                self.assertEqual(snapshot, {
                    "total_ram_bytes": 2**30,
                    "available_ram_bytes": None,
                    "devices": [],
                })
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_profile_select_dry_run_when_mutations_enabled(self) -> None:
        cfg = AdminConfig(
            host="127.0.0.1",
            port=0,
            tuples_dir=REPO_ROOT / "tuples",
            profile_dirs=(REPO_ROOT / "packaging/tuned/profiles",),
            allow_mutations=True,
        )
        server = create_server(cfg)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            status, res = self._request(
                f"{base}/api/v1/profiles/select",
                method="POST",
                body={"profile": "smoothllm-performance", "dry_run": True},
            )
            self.assertEqual(status, 200)
            self.assertTrue(res["dry_run"])
            self.assertEqual(res["target_profile"], "smoothllm-performance")

            status_wol, res_wol = self._request(
                f"{base}/api/v1/power/enable-wol",
                method="POST",
                body={"dry_run": True},
            )
            # 200 if host has physical Ethernet NICs, 400 if none (e.g. minimal container)
            self.assertIn(status_wol, (200, 400))
            if status_wol == 200:
                self.assertTrue(all(a["dry_run"] for a in res_wol["actions"]))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_network_radiance_and_power_mutations_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            netd = Path(tmp) / "networkd"
            netd.mkdir(parents=True)
            iface = root / "sys/class/net/net1"
            (iface / "device").mkdir(parents=True)
            (iface / "address").write_text("a8:a1:59:3f:08:41\n", encoding="utf-8")
            (iface / "operstate").write_text("up\n", encoding="utf-8")

            gpu0 = root / "sys/class/drm/card0/device"
            gpu0.mkdir(parents=True)
            (gpu0 / "vendor").write_text("0x1002\n", encoding="utf-8")
            (gpu0 / "power_dpm_force_performance_level").write_text("auto\n", encoding="utf-8")
            (gpu0 / "pp_power_profile_mode").write_text(
                "NUM MODE_NAME\n  0 BOOTUP_DEFAULT*:\n  5 COMPUTE :\n", encoding="utf-8"
            )

            power_cfg_path = Path(tmp) / "power.json"
            rad_cfg_path = Path(tmp) / "radiance.yaml"
            rad_cfg_path.write_text("tp: 2\nkv-cache-dtype: i8\nmax-num-seqs: 8\n", encoding="utf-8")

            cfg = AdminConfig(
                host="127.0.0.1",
                port=0,
                tuples_dir=REPO_ROOT / "tuples",
                profile_dirs=(REPO_ROOT / "packaging/tuned/profiles",),
                allow_mutations=True,
                power_config_path=power_cfg_path,
                networkd_dir=netd,
                radiance_config_path=rad_cfg_path,
                radiance_binary_path=Path(tmp) / "no-radiance",
                system_root=root,
            )
            server = create_server(cfg)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                status, res = self._request(
                    f"{base}/api/v1/network/configure",
                    method="POST",
                    body={
                        "interface": "net1",
                        "mode": "static",
                        "address": "192.168.1.252/23",
                        "gateway": "192.168.1.1",
                        "dns": ["192.168.1.1"],
                        "metric": 100,
                        "dry_run": True,
                    },
                )
                self.assertEqual(status, 200)
                self.assertTrue(res["dry_run"])
                self.assertIn("Address=192.168.1.252/23", res["config_content"])

                status, res = self._request(
                    f"{base}/api/v1/radiance/configure",
                    method="POST",
                    body={"kv_cache_dtype": "bf16", "max_num_seqs": 4, "restart": False},
                )
                self.assertEqual(status, 200)
                self.assertEqual(res["config"]["kv-cache-dtype"], "bf16")
                self.assertEqual(res["config"]["max-num-seqs"], 4)

                status, res = self._request(
                    f"{base}/api/v1/radiance/service",
                    method="POST",
                    body={"action": "restart", "dry_run": True},
                )
                self.assertEqual(status, 200)
                self.assertEqual(res["command"], ["systemctl", "restart", "radiance.service"])

                status, res = self._request(
                    f"{base}/api/v1/power/config",
                    method="POST",
                    body={"idle_timeout_s": 600, "stop_services_before_sleep": ["radiance.service"]},
                )
                self.assertEqual(status, 200)
                self.assertEqual(res["config"]["idle_timeout_s"], 600)
                self.assertTrue(power_cfg_path.is_file())

                status, res = self._request(
                    f"{base}/api/v1/power/sleep-daemon",
                    method="POST",
                    body={"enabled": True, "dry_run": True},
                )
                self.assertEqual(status, 200)
                self.assertEqual(res["command"], ["systemctl", "enable", "--now", "smoothllm-sleepd.service"])

                status, pinfo = self._request(f"{base}/api/v1/power")
                self.assertEqual(status, 200)
                self.assertIn("compute_auto", pinfo["amd_dpm_policies"])
                self.assertIn("layer_split_high", pinfo["amd_dpm_policies"])
                self.assertEqual(pinfo["amd_dpm_state"]["card0"]["dpm_level"], "auto")

                status, dpm_res = self._request(
                    f"{base}/api/v1/power/dpm",
                    method="POST",
                    body={"policy": "layer_split_high"},
                )
                self.assertEqual(status, 200)
                self.assertTrue(dpm_res["ok"])
                self.assertEqual((gpu0 / "power_dpm_force_performance_level").read_text().strip(), "high")

                status, rst_res = self._request(
                    f"{base}/api/v1/power/dpm",
                    method="POST",
                    body={"policy": "restore"},
                )
                self.assertEqual(status, 200)
                self.assertTrue(rst_res["ok"])
                self.assertEqual((gpu0 / "power_dpm_force_performance_level").read_text().strip(), "auto")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_static_ui_serving_and_traversal_protection(self) -> None:
        cfg = AdminConfig(
            host="127.0.0.1",
            port=0,
            tuples_dir=REPO_ROOT / "tuples",
            ui_dir=REPO_ROOT / "ui",
        )
        server = create_server(cfg)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(f"{base}/", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("text/html", resp.headers.get("Content-Type", ""))
                body = resp.read().decode("utf-8")
                self.assertIn("SmoothLLM", body)

            with urllib.request.urlopen(f"{base}/app.js", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("javascript", resp.headers.get("Content-Type", ""))

            status, _ = self._request(f"{base}/..%2FREADME.md")
            self.assertIn(status, (400, 404))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
