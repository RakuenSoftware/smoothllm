"""Unified release qualification gate combining tuple, topology, rollback, and ABI checks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from smoothllm.abi import audit_binary_abi
from smoothllm.tuples import CheckResult, verify_system_against_tuple


def evaluate_qualification_gate(
    report: dict[str, Any],
    tuple_spec: dict[str, Any],
    topology: dict[str, Any],
    rollback_status: dict[str, Any],
    binary_paths: list[Path] | None = None,
    require_rollback: bool = True,
    fail_on_pcie_degraded: bool = False,
) -> dict[str, Any]:
    """Run all Milestone 0.1/0.2 qualification gates and return a unified pass/fail report."""
    tuple_res = verify_system_against_tuple(report, tuple_spec)
    checks: list[CheckResult] = list(tuple_res.checks)

    # PCIe link health gate
    degraded_gpus = [
        g
        for g in topology.get("gpus", [])
        if g.get("pcie_width_degraded") or g.get("pcie_speed_degraded")
    ]
    if degraded_gpus:
        desc = ", ".join(
            f"{g['card']}({g.get('current_link_speed')} x{g.get('current_link_width')} "
            f"< max {g.get('max_link_speed')} x{g.get('max_link_width')})"
            for g in degraded_gpus
        )
        checks.append(
            CheckResult(
                "topology.pcie_link",
                "fail" if fail_on_pcie_degraded else "warn",
                f"degraded PCIe link detected: {desc}",
            )
        )
    else:
        checks.append(CheckResult("topology.pcie_link", "pass", "no degraded GPU PCIe links"))

    # Rollback readiness gate
    if rollback_status.get("rollback_available"):
        fallbacks = rollback_status.get("fallback_candidates", [])
        checks.append(
            CheckResult(
                "rollback.ready",
                "pass",
                f"{len(fallbacks)} non-experimental fallback kernel(s) installed",
            )
        )
    else:
        checks.append(
            CheckResult(
                "rollback.ready",
                "fail" if require_rollback else "warn",
                "no non-experimental fallback kernel installed",
            )
        )

    # Optional binary ABI gates (e.g. llama-cli, llama-bench)
    for bin_path in binary_paths or []:
        try:
            abi = audit_binary_abi(bin_path)
        except (FileNotFoundError, RuntimeError) as exc:
            checks.append(CheckResult(f"abi.{bin_path.name}", "fail", str(exc)))
            continue
        if abi["passed"]:
            checks.append(
                CheckResult(
                    f"abi.{bin_path.name}",
                    "pass",
                    f"{abi['resolved_count']} libs resolved cleanly "
                    f"(rocm={abi['rocm_generations'] or 'none'}, cuda={abi['cuda_versions'] or 'none'})",
                )
            )
        else:
            checks.append(
                CheckResult(
                    f"abi.{bin_path.name}",
                    "fail",
                    "; ".join(abi["issues"]),
                )
            )

    passed = all(c.status != "fail" for c in checks)
    return {
        "schema_version": 1,
        "tuple_id": tuple_res.tuple_id,
        "tier": tuple_res.tier,
        "passed": passed,
        "summary": {
            "pass": sum(1 for c in checks if c.status == "pass"),
            "warn": sum(1 for c in checks if c.status == "warn"),
            "fail": sum(1 for c in checks if c.status == "fail"),
        },
        "checks": [c.to_dict() for c in checks],
    }
