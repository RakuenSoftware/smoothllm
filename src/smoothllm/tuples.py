"""Qualified tuple manifest loading and live-system verification."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class CheckResult:
    name: str
    status: str  # "pass", "warn", "fail"
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "status": self.status, "detail": self.detail}


@dataclass
class TupleVerificationResult:
    tuple_id: str
    tier: str
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(c.status != "fail" for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tuple_id": self.tuple_id,
            "tier": self.tier,
            "passed": self.passed,
            "summary": {
                "pass": sum(1 for c in self.checks if c.status == "pass"),
                "warn": sum(1 for c in self.checks if c.status == "warn"),
                "fail": sum(1 for c in self.checks if c.status == "fail"),
            },
            "checks": [c.to_dict() for c in self.checks],
        }


def _split_deb_version(ver: str) -> tuple[int, str, str]:
    epoch = 0
    rest = ver
    if ":" in rest:
        ep, rest = rest.split(":", 1)
        epoch = int(ep) if ep.isdigit() else 0
    if "-" in rest:
        upstream, revision = rest.rsplit("-", 1)
    else:
        upstream, revision = rest, ""
    return epoch, upstream, revision


def _deb_char_order(ch: str) -> int:
    if ch == "~":
        return -1
    if ch == "":
        return 0
    if ch.isalpha():
        return ord(ch)
    return ord(ch) + 256


def _compare_deb_part(a: str, b: str) -> int:
    i, j = 0, 0
    la, lb = len(a), len(b)
    while i < la or j < lb:
        # Compare non-digit prefixes
        while (i < la and not a[i].isdigit()) or (j < lb and not b[j].isdigit()):
            ca = a[i] if (i < la and not a[i].isdigit()) else ""
            cb = b[j] if (j < lb and not b[j].isdigit()) else ""
            if ca != cb:
                return -1 if _deb_char_order(ca) < _deb_char_order(cb) else 1
            if i < la and not a[i].isdigit():
                i += 1
            if j < lb and not b[j].isdigit():
                j += 1
        # Compare numeric parts
        ia = i
        while i < la and a[i].isdigit():
            i += 1
        jb = j
        while j < lb and b[j].isdigit():
            j += 1
        na = int(a[ia:i]) if ia < i else 0
        nb = int(b[jb:j]) if jb < j else 0
        if na != nb:
            return -1 if na < nb else 1
    return 0


def compare_deb_versions(a: str, b: str) -> int:
    """Compare two Debian version strings. Returns -1 if a < b, 0 if a == b, 1 if a > b."""
    ea, ua, ra = _split_deb_version(a)
    eb, ub, rb = _split_deb_version(b)
    if ea != eb:
        return -1 if ea < eb else 1
    cmp_u = _compare_deb_part(ua, ub)
    if cmp_u != 0:
        return cmp_u
    return _compare_deb_part(ra, rb)


def load_tuple(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or "tuple_id" not in data:
        raise ValueError(f"Invalid SmoothLLM tuple manifest: {path}")
    return data


def verify_system_against_tuple(
    report: dict[str, Any],
    tuple_spec: dict[str, Any],
) -> TupleVerificationResult:
    result = TupleVerificationResult(
        tuple_id=tuple_spec["tuple_id"],
        tier=tuple_spec.get("tier", "experimental"),
    )

    # 1. OS check
    expected_os = tuple_spec.get("os", {})
    actual_os = report.get("os", {})
    if (
        actual_os.get("id") == expected_os.get("id")
        and actual_os.get("version_codename") == expected_os.get("version_codename")
    ):
        result.checks.append(
            CheckResult(
                "os.release",
                "pass",
                f"{actual_os.get('id')} {actual_os.get('version_codename')}",
            )
        )
    else:
        result.checks.append(
            CheckResult(
                "os.release",
                "fail",
                f"expected {expected_os.get('id')} {expected_os.get('version_codename')}, "
                f"got {actual_os.get('id')} {actual_os.get('version_codename')}",
            )
        )

    # 2. Kernel release & experimental-variant check
    expected_kernel = tuple_spec.get("kernel", {})
    actual_kernel = report.get("kernel", {})
    release = actual_kernel.get("release", "")
    pattern = expected_kernel.get("release_pattern", "")
    if pattern and re.search(pattern, release):
        result.checks.append(CheckResult("kernel.release", "pass", f"running {release}"))
    else:
        result.checks.append(
            CheckResult(
                "kernel.release",
                "fail",
                f"expected release matching '{pattern}', got '{release}'",
            )
        )

    if not expected_kernel.get("allow_experimental_variant", False) and actual_kernel.get(
        "is_experimental_variant", False
    ):
        result.checks.append(
            CheckResult(
                "kernel.variant",
                "fail",
                f"experimental SmoothKernel variant '{release}' is not allowed in this tuple",
            )
        )
    else:
        result.checks.append(CheckResult("kernel.variant", "pass", "non-experimental kernel"))

    is_rc = actual_kernel.get("is_rc_kernel", bool(re.search(r"-rc\d+", release)))
    allow_rc = expected_kernel.get("allow_rc_kernel", False) and tuple_spec.get("tier") != "qualified"
    if is_rc and not allow_rc:
        result.checks.append(
            CheckResult(
                "kernel.rc_policy",
                "fail",
                f"RC kernel '{release}' is not permitted for this tuple (tier={tuple_spec.get('tier')})",
            )
        )
    else:
        result.checks.append(CheckResult("kernel.rc_policy", "pass", "non-RC kernel"))

    # Required kernel modules
    loaded_mods = set(actual_kernel.get("loaded_compute_modules", []))
    for mod in expected_kernel.get("required_modules", []):
        if mod in loaded_mods:
            result.checks.append(CheckResult(f"kernel.module.{mod}", "pass", f"{mod} loaded"))
        else:
            result.checks.append(
                CheckResult(f"kernel.module.{mod}", "fail", f"required module '{mod}' not loaded")
            )

    # 3. Packages: forbidden packages
    installed_pkgs = report.get("runtimes", {}).get("tracked_packages", {})
    forbidden = tuple_spec.get("forbidden_packages", [])
    found_forbidden = [pkg for pkg in forbidden if pkg in installed_pkgs]
    if found_forbidden:
        result.checks.append(
            CheckResult(
                "packages.forbidden",
                "fail",
                f"forbidden packages installed: {', '.join(found_forbidden)}",
            )
        )
    else:
        result.checks.append(
            CheckResult("packages.forbidden", "pass", "no forbidden metapackages or conflicting drivers")
        )

    # 4. ROCm stack check
    rocm_spec = tuple_spec.get("stacks", {}).get("rocm", {})
    if rocm_spec.get("enabled"):
        prefix = rocm_spec.get("install_prefix", "")
        prefixes = report.get("runtimes", {}).get("rocm_prefixes", [])
        if prefix and prefix in prefixes:
            result.checks.append(CheckResult("rocm.prefix", "pass", f"{prefix} present"))
        else:
            result.checks.append(
                CheckResult("rocm.prefix", "fail", f"expected ROCm prefix '{prefix}' not found")
            )
        for pkg in rocm_spec.get("runtime_packages", []):
            if pkg in installed_pkgs:
                result.checks.append(
                    CheckResult(f"rocm.pkg.{pkg}", "pass", f"{pkg} {installed_pkgs[pkg]}")
                )
            else:
                result.checks.append(
                    CheckResult(f"rocm.pkg.{pkg}", "fail", f"required ROCm package '{pkg}' not installed")
                )

    # 5. Vulkan / Mesa & firmware checks
    vk_spec = tuple_spec.get("stacks", {}).get("vulkan", {})
    if vk_spec.get("enabled"):
        mesa_ver = installed_pkgs.get("mesa-vulkan-drivers")
        mesa_min = vk_spec.get("mesa_min_version")
        if mesa_ver and mesa_min and compare_deb_versions(mesa_ver, mesa_min) >= 0:
            result.checks.append(
                CheckResult("vulkan.mesa", "pass", f"mesa-vulkan-drivers {mesa_ver} >= {mesa_min}")
            )
        else:
            result.checks.append(
                CheckResult(
                    "vulkan.mesa",
                    "fail",
                    f"mesa-vulkan-drivers '{mesa_ver or 'missing'}' < required '{mesa_min}'",
                )
            )

        fw_pkg = vk_spec.get("firmware_package", "firmware-amd-graphics")
        fw_ver = installed_pkgs.get(fw_pkg)
        fw_min = vk_spec.get("firmware_min_version")
        if fw_ver and fw_min and compare_deb_versions(fw_ver, fw_min) >= 0:
            result.checks.append(
                CheckResult(
                    "vulkan.firmware",
                    "pass",
                    f"{fw_pkg} {fw_ver} >= {fw_min}",
                )
            )
        else:
            result.checks.append(
                CheckResult(
                    "vulkan.firmware",
                    "fail",
                    f"{fw_pkg} '{fw_ver or 'missing'}' < required '{fw_min}'",
                )
            )

    # 5b. CUDA stack check
    cuda_spec = tuple_spec.get("stacks", {}).get("cuda", {})
    if cuda_spec.get("enabled"):
        driver_min = cuda_spec.get("driver_min_version")
        for pkg in cuda_spec.get("driver_packages", []):
            ver = installed_pkgs.get(pkg)
            if ver and (not driver_min or compare_deb_versions(ver, driver_min) >= 0):
                result.checks.append(CheckResult(f"cuda.driver.{pkg}", "pass", f"{pkg} {ver}"))
            else:
                result.checks.append(
                    CheckResult(
                        f"cuda.driver.{pkg}",
                        "fail",
                        f"{pkg} '{ver or 'missing'}' < required '{driver_min or 'present'}'",
                    )
                )
        for pkg in cuda_spec.get("toolkit_packages", []):
            ver = installed_pkgs.get(pkg)
            if ver:
                result.checks.append(CheckResult(f"cuda.toolkit.{pkg}", "pass", f"{pkg} {ver}"))
            else:
                result.checks.append(
                    CheckResult(
                        f"cuda.toolkit.{pkg}",
                        "fail",
                        f"required CUDA toolkit package '{pkg}' not installed",
                    )
                )

    # 6. Safety guardrails
    guardrails_spec = tuple_spec.get("guardrails", {})
    actual_guardrails = report.get("guardrails", {})
    env_overrides = actual_guardrails.get("env_overrides", {})
    bad_env = [k for k in guardrails_spec.get("forbid_global_env", []) if k in env_overrides]
    if bad_env or actual_guardrails.get("etc_ld_so_preload"):
        detail_parts = []
        if bad_env:
            detail_parts.append(f"global env set: {', '.join(bad_env)}")
        if actual_guardrails.get("etc_ld_so_preload"):
            detail_parts.append("/etc/ld.so.preload is non-empty")
        result.checks.append(CheckResult("guardrails.loader", "fail", "; ".join(detail_parts)))
    else:
        result.checks.append(CheckResult("guardrails.loader", "pass", "no global loader overrides"))

    unsafe_cmdline = actual_guardrails.get("unsafe_kernel_cmdline", [])
    if unsafe_cmdline:
        result.checks.append(
            CheckResult(
                "guardrails.kernel_cmdline",
                "fail",
                f"safety guardrail disabled in /proc/cmdline: {', '.join(unsafe_cmdline)}",
            )
        )
    else:
        result.checks.append(
            CheckResult("guardrails.kernel_cmdline", "pass", "mitigations, IOMMU, and watchdogs not disabled")
        )

    if actual_guardrails.get("global_busy_poll_enabled"):
        result.checks.append(
            CheckResult(
                "guardrails.busy_poll",
                "fail",
                "global net.core.busy_poll or busy_read is non-zero",
            )
        )
    else:
        result.checks.append(
            CheckResult("guardrails.busy_poll", "pass", "no global network busy polling")
        )

    # Device nodes
    gpus = report.get("gpus", {})
    req_nodes = guardrails_spec.get("require_device_nodes", [])
    if "/dev/kfd" in req_nodes:
        kfd = gpus.get("kfd", {})
        if kfd.get("exists"):
            result.checks.append(CheckResult("device.kfd", "pass", f"/dev/kfd mode={kfd.get('mode')}"))
        else:
            result.checks.append(CheckResult("device.kfd", "fail", "/dev/kfd not present"))

    if "/dev/nvidiactl" in req_nodes:
        nvctl = gpus.get("nvidiactl", {})
        if nvctl.get("exists"):
            result.checks.append(
                CheckResult("device.nvidiactl", "pass", f"/dev/nvidiactl mode={nvctl.get('mode')}")
            )
        else:
            result.checks.append(
                CheckResult("device.nvidiactl", "fail", "/dev/nvidiactl not present")
            )

    if guardrails_spec.get("require_render_nodes", False):
        render_nodes = [n for n in gpus.get("render_nodes", []) if n.get("exists")]
        if render_nodes:
            result.checks.append(
                CheckResult(
                    "device.render_nodes",
                    "pass",
                    f"{len(render_nodes)} render node(s) present",
                )
            )
        else:
            result.checks.append(
                CheckResult("device.render_nodes", "fail", "no /dev/dri/renderD* nodes present")
            )

    return result


def render_apt_preferences(tuple_spec: dict[str, Any]) -> str:
    """Generate a deterministic Debian APT preferences file from a tuple manifest."""
    tuple_id = tuple_spec["tuple_id"]
    lines = [
        f"# Generated from SmoothLLM tuple manifest: {tuple_id} (tier={tuple_spec.get('tier', 'experimental')})",
        "# Do not edit manually; regenerate via: smoothllm-diag tuple render-pins <tuple.json>",
        "",
    ]

    forbidden = tuple_spec.get("forbidden_packages", [])
    if forbidden:
        lines.extend(
            [
                f"Package: {' '.join(forbidden)}",
                "Pin: release *",
                "Pin-Priority: -1",
                "",
            ]
        )

    stacks = tuple_spec.get("stacks", {})
    rocm = stacks.get("rocm", {})
    if rocm.get("enabled"):
        minor = str(rocm.get("minor_release", ""))
        install_prefix = str(rocm.get("install_prefix", ""))
        repo_uri = str(rocm.get("repo_uri", ""))
        is_therock = (
            install_prefix.startswith("/opt/smoothllm/therock")
            or minor.startswith("therock")
            or ("updates.rakuensoftware.com" in repo_uri)
        )
        if is_therock:
            suite = str(rocm.get("repo_suite", "smoothllm"))
            lines.extend(
                [
                    "Package: smoothllm-rocm-therock smoothllm-rocm-therock-*",
                    f"Pin: release a={suite}",
                    "Pin-Priority: 900",
                    "",
                ]
            )
        else:
            lines.extend(
                [
                    "Package: *",
                    "Pin: origin stable.repo.amd.com",
                    "Pin-Priority: 100",
                    "",
                    f"Package: amdrocm{minor}-* amdrocm-core-sdk{minor}-*",
                    "Pin: origin stable.repo.amd.com",
                    "Pin-Priority: 900",
                    "",
                ]
            )

    cuda = stacks.get("cuda", {})
    if cuda.get("enabled"):
        pkgs = list(cuda.get("driver_packages", [])) + list(cuda.get("toolkit_packages", []))
        lines.extend(
            [
                "Package: *",
                "Pin: origin developer.download.nvidia.com",
                "Pin-Priority: 100",
                "",
            ]
        )
        if pkgs:
            lines.extend(
                [
                    f"Package: {' '.join(pkgs)}",
                    "Pin: origin developer.download.nvidia.com",
                    "Pin-Priority: 900",
                    "",
                ]
            )

    vk = stacks.get("vulkan", {})
    if vk.get("enabled") and vk.get("source"):
        vk_pkgs = list(vk.get("packages", []))
        if vk_pkgs:
            lines.extend(
                [
                    f"Package: {' '.join(vk_pkgs)}",
                    f"Pin: release n={vk['source']}",
                    "Pin-Priority: 600",
                    "",
                ]
            )

    return "\n".join(lines).rstrip() + "\n"
