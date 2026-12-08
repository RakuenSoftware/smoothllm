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
                self.assertIn("sleep_eligibility", pwr)

                status, storage = self._request(f"{base}/api/v1/storage", token="secret-token")
                self.assertEqual(status, 200)
                self.assertIn("models", storage)
                self.assertIn("engines", storage)
                self.assertIn("summary", storage)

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
                self.assertEqual(len(benches["benchmarks"]), 1)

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
                    "/api/v1/apt",
                    "/api/v1/power",
                    "/api/v1/power/enable-wol",
                    "/api/v1/storage",
                    "/api/v1/storage/clean",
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
                status, err = self._request(
                    f"{base}/api/v1/profiles/select",
                    method="POST",
                    token="secret-token",
                    body={"profile": "smoothllm-general", "dry_run": True},
                )
                self.assertEqual(status, 403)
                self.assertIn("mutation disabled", err["error"])

                status, err = self._request(
                    f"{base}/api/v1/power/enable-wol",
                    method="POST",
                    token="secret-token",
                    body={"dry_run": True},
                )
                self.assertEqual(status, 403)
                self.assertIn("mutation disabled", err["error"])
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

            # End-to-end GUI storage scan (?dir=...) + dry-run + remove_model
            with tempfile.TemporaryDirectory() as mtmp:
                model_file = Path(mtmp) / "gui-test-model.gguf"
                model_file.write_bytes(b"g" * 2048)

                st_code, st_data = self._request(f"{base}/api/v1/storage?dir={urllib.parse.quote(mtmp)}")
                self.assertEqual(st_code, 200)
                matched = [m for m in st_data["models"]["models"] if m["name"] == "gui-test-model.gguf"]
                self.assertEqual(len(matched), 1)
                model_id = matched[0]["id"]

                dry_code, dry_res = self._request(
                    f"{base}/api/v1/storage/clean",
                    method="POST",
                    body={"action": "remove_model", "query": model_id, "extra_dirs": [mtmp], "dry_run": True},
                )
                self.assertEqual(dry_code, 200)
                self.assertEqual(dry_res["status"], "dry_run")
                self.assertTrue(model_file.exists())

                del_code, del_res = self._request(
                    f"{base}/api/v1/storage/clean",
                    method="POST",
                    body={"action": "remove_model", "query": model_id, "extra_dirs": [mtmp], "dry_run": False},
                )
                self.assertEqual(del_code, 200)
                self.assertEqual(del_res["status"], "removed")
                self.assertFalse(model_file.exists())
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
