"""Integration tests for smoothiso wrapper scripts and APT pinning."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestIsoWrapper(unittest.TestCase):
    def test_packages_sh_emits_pinned_packages_and_no_forbidden_ones(self) -> None:
        proc = subprocess.run(
            ["bash", str(REPO_ROOT / "iso/packages.sh")],
            capture_output=True,
            text=True,
            check=True,
        )
        pkgs = set(proc.stdout.splitlines())
        self.assertIn("linux-image-7.2.15-87-smoothkernel", pkgs)
        self.assertIn("amdrocm10.2-gfx1100", pkgs)
        self.assertIn("mesa-vulkan-drivers", pkgs)
        for forbidden in ("linux-image-smoothkernel", "amdgpu-dkms", "amdrocm", "amdrocm-core-sdk"):
            self.assertNotIn(forbidden, pkgs)

    def test_embed_sh_stages_rootfs_and_working_clis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(
                ["bash", str(REPO_ROOT / "iso/embed.sh"), str(root)],
                check=True,
            )
            self.assertTrue((root / "etc/apt/preferences.d/90-smoothllm-pins.pref").is_file())
            self.assertTrue((root / "etc/udev/rules.d/70-smoothllm-compute.rules").is_file())
            self.assertTrue((root / "usr/share/smoothllm/tuples/0.1-gfx1100.json").is_file())

            diag_bin = root / "usr/local/bin/smoothllm-diag"
            bench_bin = root / "usr/local/bin/smoothllm-bench"
            self.assertTrue(diag_bin.is_file())
            self.assertTrue(bench_bin.is_file())

            # Test invoking the staged wrapper script with PYTHONPATH pointed at staged lib
            proc = subprocess.run(
                [
                    "python3",
                    "-m",
                    "smoothllm.diag_cli",
                    "--version",
                ],
                env={"PYTHONPATH": str(root / "usr/lib/smoothllm")},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("smoothllm-diag", proc.stdout)

    def test_preseed_and_iso_builder_scripts_valid(self) -> None:
        preseed = (REPO_ROOT / "iso/preseed.cfg").read_text(encoding="utf-8")
        self.assertIn("apt-setup/non-free-firmware boolean true", preseed)
        self.assertIn("sudo", preseed)
        self.assertIn("preseed/late_command", preseed)
        self.assertIn("post-install.sh", preseed)

        subprocess.run(["bash", "-n", str(REPO_ROOT / "iso/build-iso.sh")], check=True)
        subprocess.run(["bash", "-n", str(REPO_ROOT / "iso/post-install.sh")], check=True)

        build_iso = (REPO_ROOT / "iso/build-iso.sh").read_text(encoding="utf-8")
        self.assertIn("/install.amd/initrd.gz", build_iso)
        self.assertIn("/install.amd/gtk/initrd.gz", build_iso)

        post_install = (REPO_ROOT / "iso/post-install.sh").read_text(encoding="utf-8")
        self.assertIn("smoothllm-apt-config_*.deb", post_install)
        self.assertIn("smoothllm-tools_*.deb", post_install)
        self.assertIn("smoothllm-tuned-profiles_*.deb", post_install)
        self.assertIn("usermod -aG sudo", post_install)
        self.assertIn("systemctl enable smoothllm-admin.service", post_install)
        self.assertIn("/etc/motd", post_install)

        release_wf = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("build-iso:", release_wf)
        self.assertIn("./iso/build-iso.sh", release_wf)
        self.assertIn("*.iso", release_wf)


if __name__ == "__main__":
    unittest.main()
