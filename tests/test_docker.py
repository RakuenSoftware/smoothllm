"""Unit tests for SmoothLLM Docker container build artifacts and CI/release wiring."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestDockerBuild(unittest.TestCase):
    def test_dockerfile_entrypoint_nginx_and_compose_present(self) -> None:
        dockerfile = (REPO_ROOT / "docker/Dockerfile").read_text(encoding="utf-8")
        self.assertIn("FROM node:22-bookworm-slim AS ui-builder", dockerfile)
        self.assertIn("FROM debian:trixie-slim AS runtime", dockerfile)
        self.assertIn("SMOOTHLLM_RAM_BANKS=16", dockerfile)
        self.assertIn("OMP_PROC_BIND=spread", dockerfile)
        self.assertIn("smooth-radiance", dockerfile)
        self.assertNotIn("HSA_OVERRIDE_GFX_VERSION", dockerfile)

        entrypoint = REPO_ROOT / "docker/entrypoint.sh"
        self.assertTrue(entrypoint.is_file())
        subprocess.run(["bash", "-n", str(entrypoint)], check=True)

        nginx_conf = (REPO_ROOT / "docker/nginx-container.conf").read_text(encoding="utf-8")
        self.assertIn("server 127.0.0.1:8421;", nginx_conf)
        self.assertIn("server 127.0.0.1:8420;", nginx_conf)
        self.assertIn("proxy_pass http://smoothllm_gateway;", nginx_conf)
        self.assertIn("proxy_pass http://smoothllm_admin;", nginx_conf)
        self.assertIn("tcp_nodelay on;", nginx_conf)
        self.assertIn("proxy_buffering off;", nginx_conf)

        compose = (REPO_ROOT / "docker/compose.yaml").read_text(encoding="utf-8")
        self.assertIn("ghcr.io/rakuensoftware/smoothllm:latest", compose)
        amd_compose = (REPO_ROOT / "docker/compose.amd.yaml").read_text(encoding="utf-8")
        self.assertIn("/dev/kfd:/dev/kfd", amd_compose)
        self.assertIn("/dev/dri:/dev/dri", amd_compose)
        nv_compose = (REPO_ROOT / "docker/compose.nvidia.yaml").read_text(encoding="utf-8")
        self.assertIn("driver: nvidia", nv_compose)

    def test_ci_and_release_workflows_wire_docker(self) -> None:
        ci = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("docker-build:", ci)
        self.assertIn("file: docker/Dockerfile", ci)

        release = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("build-docker:", release)
        self.assertIn("ghcr.io/rakuensoftware/smoothllm:", release)


if __name__ == "__main__":
    unittest.main()
