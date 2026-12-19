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
        self.assertIn("linux-image-7.2.15-93-smoothkernel", pkgs)
        self.assertIn("smoothllm-rocm-therock", pkgs)
        self.assertIn("smoothllm-rocm-therock-gfx1100", pkgs)
        self.assertIn("smoothllm-rocm-therock-gfx906", pkgs)
        self.assertIn("smooth-radiance", pkgs)
        self.assertIn("mesa-vulkan-drivers", pkgs)
        self.assertIn("smoothllm-ui", pkgs)
        self.assertIn("smoothllm-aimee-cli", pkgs)
        self.assertIn("smoothllm-aimee-server", pkgs)
        self.assertIn("smoothllm-aimee-native", pkgs)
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
            self.assertTrue((root / "usr/share/smoothllm/backends/aimee-native.json").is_file())
            self.assertTrue((root / "usr/share/smoothllm/ui/index.html").is_file())
            self.assertTrue((root / "usr/share/smoothllm/ui-fallback/index.html").is_file())

            for unit in (
                "smoothllm-hostctl.service",
                "smoothllm-admin.service",
                "smoothllm-deploy@.service",
                "smoothllm-aimee-native@.service",
                "smoothllm-aimee-server.service",
                "smoothllm-sleepd.service",
            ):
                self.assertTrue((root / "usr/lib/systemd/system" / unit).is_file(), f"missing staged unit {unit}")

            for cli in (
                "smoothllm-diag",
                "smoothllm-bench",
                "smoothllm-admin",
                "smoothllm-hostctl",
                "smoothllm-power",
                "smoothllm-wake",
            ):
                self.assertTrue((root / "usr/local/bin" / cli).is_file(), f"missing staged CLI {cli}")

            # Test invoking the staged wrapper modules with PYTHONPATH pointed at staged lib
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
        for hook in ("embed.sh", "packages.sh", "configure.sh", "firstboot.sh"):
            subprocess.run(["bash", "-n", str(REPO_ROOT / "iso/hooks" / hook)], check=True)

        kernel_ver = (REPO_ROOT / "iso/smoothkernel-version").read_text(encoding="utf-8").strip()
        self.assertTrue(kernel_ver.startswith("v"), f"unexpected smoothkernel-version: {kernel_ver}")

        product_env = (REPO_ROOT / "iso/product.env").read_text(encoding="utf-8")
        self.assertIn('PRODUCT_ID="smoothllm"', product_env)
        self.assertIn('WEB_API_PORT="8420"', product_env)
        self.assertIn('WEB_UI_ROOT="/usr/share/smoothllm/ui"', product_env)
        self.assertIn('ADMIN_EXTRA_GROUPS="render,video"', product_env)
        self.assertIn("sudo", product_env)

        build_iso = (REPO_ROOT / "iso/build-iso.sh").read_text(encoding="utf-8")
        self.assertIn("build-product-iso.sh", build_iso)
        self.assertIn("SMOOTHISO_DIR", build_iso)

        hooks_configure = (REPO_ROOT / "iso/hooks/configure.sh").read_text(encoding="utf-8")
        self.assertIn("SMOOTHLLM_ADMIN_HOST=127.0.0.1", hooks_configure)
        self.assertIn("SMOOTHLLM_HOSTCTL_SOCKET=/run/smoothllm/hostctl.sock", hooks_configure)
        self.assertIn("chmod 0751 \"$TARGET/var/lib/smoothllm\"", hooks_configure)
        self.assertIn("smoothllm-admin.conf", hooks_configure)
        self.assertIn("/etc/nginx/sites-available/smoothllm", hooks_configure)
        self.assertIn("systemctl enable smoothllm-hostctl.service", hooks_configure)
        self.assertIn("systemctl enable smoothllm-admin.service", hooks_configure)
        self.assertIn("smoothllm-aimee-server.service", hooks_configure)

        hooks_firstboot = (REPO_ROOT / "iso/hooks/firstboot.sh").read_text(encoding="utf-8")
        self.assertIn("systemctl enable smoothllm-hostctl.service", hooks_firstboot)
        self.assertIn("systemctl --no-block restart smoothllm-hostctl.service", hooks_firstboot)
        self.assertIn("smoothllm-aimee-server.service", hooks_firstboot)

        release_wf = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("build-iso:", release_wf)
        self.assertIn("RakuenSoftware/smoothiso/.github/workflows/build-product-iso.yml@main", release_wf)
        self.assertIn("*.iso", release_wf)


if __name__ == "__main__":
    unittest.main()
