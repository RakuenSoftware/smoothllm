"""CLI entry point for smoothllm-diag."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from smoothllm import __version__
from smoothllm.abi import audit_binary_abi, audit_process_maps
from smoothllm.apt_check import inspect_apt_config
from smoothllm.gate import evaluate_qualification_gate
from smoothllm.inventory import discover_inventory
from smoothllm.manifest import build_runtime_manifest
from smoothllm.matrix import render_support_matrix
from smoothllm.profiles import DEFAULT_PROFILE_DIRS, get_active_profile, list_profiles, select_profile
from smoothllm.recommend import recommend_tuples
from smoothllm.rollback import (
    DEFAULT_SNAPSHOT_DIR,
    build_rollback_plan,
    inspect_rollback_status,
    load_last_known_good,
    record_known_good_snapshot,
)
from smoothllm.system import check_host_idle, collect_system_report
from smoothllm.topology import probe_topology
from smoothllm.tuples import load_tuple, render_apt_preferences, verify_system_against_tuple


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _format_bytes(num: int) -> str:
    if num <= 0:
        return "0 B"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if num < 1024 or unit == "TiB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{num} B"
        num /= 1024  # type: ignore[assignment]
    return f"{num} B"


def _print_inspect_human(report: dict[str, Any]) -> None:
    os_info = report["os"]
    k = report["kernel"]
    cpu = report["cpu"]
    mem = report["memory"]
    gpus = report["gpus"]
    rt = report["runtimes"]
    gr = report["guardrails"]
    is_idle, idle_reasons = check_host_idle(report)

    print(f"SmoothLLM Diagnostics (v{__version__})")
    print(f"  OS:        {os_info['pretty_name']} ({os_info['architecture']})")
    print(
        f"  Kernel:    {k['release']} "
        f"(smoothkernel={k['is_smoothkernel']}, exp={k['is_experimental_variant']})"
    )
    if k.get("sched_bore_sysctl") is not None:
        print(f"  BORE:      sched_bore={k['sched_bore_sysctl']}")
    if k.get("loaded_compute_modules"):
        print(f"  Modules:   {', '.join(k['loaded_compute_modules'])}")
    print(
        f"  CPU:       {cpu['model_name']} "
        f"({cpu['physical_cores']}C/{cpu['logical_cpus']}T, {cpu.get('x86_64_hwcaps_level', '?')}, "
        f"drv={cpu.get('scaling_driver', '?')}, gov={cpu['scaling_governor']}, "
        f"epp={cpu.get('energy_performance_preference', '?')})"
    )
    print(f"  ISA:       {', '.join(cpu['isa_flags']) or 'none detected'}")
    print(
        f"  Memory:    {_format_bytes(mem['total_bytes'])} total, "
        f"{_format_bytes(mem['available_bytes'])} avail, "
        f"NUMA nodes={mem['numa_node_count']}"
    )
    print(f"  GPUs:      {len(gpus['drm_devices'])} DRM device(s)")
    for gpu in gpus["drm_devices"]:
        vram = ""
        if "vram_total_bytes" in gpu:
            vram = f", VRAM={_format_bytes(gpu['vram_used_bytes'])}/{_format_bytes(gpu['vram_total_bytes'])}"
        print(
            f"    - {gpu['card']}: {gpu['vendor']} {gpu['device_id']} "
            f"(driver={gpu['driver']}, PCIe={gpu.get('pcie_link_speed') or '?'} "
            f"x{gpu.get('pcie_link_width') or '?'}{vram})"
        )
    print(
        f"  Devices:   /dev/kfd={'present' if gpus['kfd'].get('exists') else 'absent'}, "
        f"render nodes={len(gpus['render_nodes'])}"
    )
    print(f"  ROCm:      {', '.join(rt['rocm_prefixes']) or 'not detected'}")
    print(f"  Vulkan:    {', '.join(rt['vulkan_devices']) or 'not detected'}")
    if rt.get("tuned_active"):
        print(f"  TuneD:     {rt['tuned_active']}")
    overrides = gr.get("env_overrides", {})
    print(
        f"  Guardrails: env_overrides={list(overrides.keys()) or 'clean'}, "
        f"ld.so.preload={'set' if gr.get('etc_ld_so_preload') else 'clean'}"
    )
    sensors = report.get("sensors", [])
    if sensors:
        sensor_bits = []
        for s in sensors:
            if s["name"] in {"amdgpu", "k10temp", "coretemp", "zenpower", "nouveau", "xe", "i915"}:
                t_str = ", ".join(f"{k}={v}C" for k, v in list(s["temps_c"].items())[:2])
                p_str = ", ".join(f"{k}={v}W" for k, v in list(s["power_w"].items())[:1])
                parts = [p for p in (t_str, p_str) if p]
                if parts:
                    sensor_bits.append(f"{s['name']}({', '.join(parts)})")
        if sensor_bits:
            print(f"  Sensors:   {'; '.join(sensor_bits)}")
    print(f"  Idle:      {'yes' if is_idle else 'no (' + '; '.join(idle_reasons) + ')'}")


def _cmd_inspect(args: argparse.Namespace) -> int:
    report = collect_system_report()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_inspect_human(report)
    return 0


def _cmd_tuple_verify(args: argparse.Namespace) -> int:
    spec = load_tuple(Path(args.tuple_path))
    report = collect_system_report()
    res = verify_system_against_tuple(report, spec)
    if args.json:
        print(json.dumps(res.to_dict(), indent=2))
    else:
        print(f"Tuple verification: {res.tuple_id} (tier={res.tier})")
        for chk in res.checks:
            marker = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}[chk.status]
            print(f"  [{marker}] {chk.name}: {chk.detail}")
        print(f"Result: {'PASS' if res.passed else 'FAIL'}")
    return 0 if res.passed else 1


def _cmd_tuple_render_pins(args: argparse.Namespace) -> int:
    spec = load_tuple(Path(args.tuple_path))
    rendered = render_apt_preferences(spec)
    if args.output:
        Path(args.output).write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


def _cmd_rollback_status(args: argparse.Namespace) -> int:
    snap_dir = Path(args.snapshot_dir) if args.snapshot_dir else DEFAULT_SNAPSHOT_DIR
    status = inspect_rollback_status(snapshot_dir=snap_dir)
    if args.json:
        print(json.dumps(status, indent=2))
    else:
        print(f"Current kernel: {status['current_kernel']}")
        print(f"GRUB_DEFAULT:   {status['grub_default'] or 'unset'}")
        print(f"Rollback ready: {'yes' if status['rollback_available'] else 'no'}")
        for k in status["installed_kernels"]:
            tags = []
            if k["is_current"]:
                tags.append("current")
            if k["is_smoothkernel"]:
                tags.append("smoothkernel")
            if k["is_experimental_variant"]:
                tags.append("experimental")
            tag_str = f" [{', '.join(tags)}]" if tags else ""
            print(f"  - {k['release']}{tag_str}")
        if status["fallback_candidates"]:
            print(f"Fallback candidates: {', '.join(status['fallback_candidates'])}")
        if status.get("last_known_good"):
            lkg = status["last_known_good"]
            print(
                f"Last-known-good: {lkg['tuple_id']} ({lkg['kernel_release']}, "
                f"verified={lkg['verified']}, recorded={lkg['recorded_utc']})"
            )
    return 0


def _cmd_rollback_record(args: argparse.Namespace) -> int:
    spec = load_tuple(Path(args.tuple_path))
    report = collect_system_report()
    res = verify_system_against_tuple(report, spec)
    if not res.passed and not args.force:
        print(
            f"error: tuple '{res.tuple_id}' verification failed; pass --force to record anyway",
            file=sys.stderr,
        )
        return 1
    snap_dir = Path(args.snapshot_dir) if args.snapshot_dir else DEFAULT_SNAPSHOT_DIR
    snap = record_known_good_snapshot(
        report=report,
        tuple_id=res.tuple_id,
        verified=res.passed,
        snapshot_dir=snap_dir,
    )
    if args.json:
        print(json.dumps(snap, indent=2))
    else:
        print(
            f"Recorded last-known-good snapshot: {snap['tuple_id']} "
            f"({snap['kernel_release']}, verified={snap['verified']}) -> {snap['snapshot_path']}"
        )
    return 0


def _cmd_rollback_plan(args: argparse.Namespace) -> int:
    snap_dir = Path(args.snapshot_dir) if args.snapshot_dir else DEFAULT_SNAPSHOT_DIR
    report = collect_system_report()
    status = inspect_rollback_status(snapshot_dir=snap_dir)
    lkg = load_last_known_good(snap_dir)
    plan = build_rollback_plan(
        current_report=report,
        rollback_status=status,
        snapshot=lkg,
        target_kernel=args.target_kernel,
    )
    if args.json:
        print(json.dumps(plan, indent=2))
    else:
        print(f"Rollback plan: {plan['current_kernel']} -> {plan['target_kernel'] or 'none'}")
        if plan["grub_menuentry"]:
            print(f"  GRUB entry: {plan['grub_menuentry']}")
        if plan["commands"]:
            print("  Commands:")
            for cmd in plan["commands"]:
                print(f"    {cmd}")
        else:
            print("  No rollback commands available.")
    return 0


def _cmd_profile_list(args: argparse.Namespace) -> int:
    search_dirs = (Path(args.profile_dir),) if args.profile_dir else DEFAULT_PROFILE_DIRS
    profiles = list_profiles(search_dirs=search_dirs)
    active = get_active_profile()
    payload = {"active_profile": active, "profiles": profiles}
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"Active TuneD profile: {active or 'none/unavailable'}")
        if not profiles:
            print("  No SmoothLLM TuneD profiles found.")
        for prof in profiles:
            marker = "*" if prof["name"] == active else " "
            print(f" {marker} {prof['name']}: {prof['summary']} (include={prof['include']})")
    return 0


def _cmd_profile_select(args: argparse.Namespace) -> int:
    search_dirs = (Path(args.profile_dir),) if args.profile_dir else DEFAULT_PROFILE_DIRS
    try:
        res = select_profile(args.name, search_dirs=search_dirs, dry_run=args.dry_run)
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        if res["dry_run"]:
            print(f"[dry-run] would run: {' '.join(res['command'])}")
        else:
            print(f"Switched TuneD profile: {res['previous_profile']} -> {res['target_profile']}")
    return 0


def _cmd_recommend(args: argparse.Namespace) -> int:
    report = collect_system_report()
    rec = recommend_tuples(report)
    if args.packages:
        for pkg in rec["recommended_channel_packages"] + rec["recommended_runtime_packages"]:
            print(pkg)
        return 0
    if args.json:
        print(json.dumps(rec, indent=2))
    else:
        print("SmoothLLM Hardware Tuple Recommendation")
        print(f"  Recommended: {', '.join(rec['recommended_tuples'])}")
        print(f"  Fallback:    {rec['fallback_tuple']}")
        print(f"  Channels:    {', '.join(rec['recommended_channel_packages'])}")
        print(f"  Runtimes:    {', '.join(rec['recommended_runtime_packages'])}")
        if rec["requires_proprietary_consent"]:
            print("  Consent:     REQUIRED (proprietary NVIDIA userspace/firmware)")
        for m in rec["matched_devices"]:
            print(f"  Matched:     {m['card']} -> {m['label']} ({m['gpu_arch']}, {m['tuple_id']})")
        for u in rec["unmatched_devices"]:
            print(
                f"  Unmatched:   {u['card']} ({u['vendor']} {u['device_id']}, driver={u['driver']}) "
                "-> using CPU/Vulkan fallback"
            )
    return 0


def _cmd_inventory(args: argparse.Namespace) -> int:
    print(json.dumps(asdict(discover_inventory()), indent=2))
    return 0


def _cmd_topology(args: argparse.Namespace) -> int:
    topo = probe_topology()
    if args.json:
        print(json.dumps(topo, indent=2))
    else:
        print("SmoothLLM Hardware Topology")
        print(f"  NUMA nodes: {len(topo['numa_nodes'])}")
        for n in topo["numa_nodes"]:
            print(f"    - node{n['node']}: CPUs {n['cpulist']}")
        print(f"  GPUs: {len(topo['gpus'])}")
        for g in topo["gpus"]:
            degraded = []
            if g["pcie_width_degraded"]:
                degraded.append("WIDTH_DEGRADED")
            if g["pcie_speed_degraded"]:
                degraded.append("SPEED_DEGRADED")
            flag = f" [{' '.join(degraded)}]" if degraded else ""
            print(
                f"    - {g['card']} ({g['pci_slot'] or '?'}): {g['vendor']} {g['device_id']} "
                f"NUMA={g['numa_node']} CPUs={g['local_cpulist'] or '?'} "
                f"PCIe={g['current_link_speed'] or '?'} x{g['current_link_width'] or '?'} "
                f"(max {g['max_link_speed'] or '?'} x{g['max_link_width'] or '?'}){flag}"
            )
        print(f"  NVMe devices: {len(topo['nvme_devices'])}")
        for d in topo["nvme_devices"]:
            print(
                f"    - {d['device']}: {d['model'] or 'unknown'} "
                f"(sched={d['scheduler'] or '?'}, ra={d['read_ahead_kb']} KiB, NUMA={d['numa_node']})"
            )
        net = topo.get("network", {})
        if net:
            print(
                f"  Network:   cc={net.get('tcp_congestion_control') or '?'}, "
                f"qdisc={net.get('default_qdisc') or '?'}, "
                f"busy_poll={net.get('busy_poll')}, busy_read={net.get('busy_read')}"
            )
    return 0


def _cmd_abi(args: argparse.Namespace) -> int:
    if bool(args.binary) == (args.pid is not None):
        print("error: specify either a binary path or --pid <pid>", file=sys.stderr)
        return 2
    try:
        if args.pid is not None:
            res = audit_process_maps(args.pid)
        else:
            res = audit_binary_abi(Path(args.binary))
    except (FileNotFoundError, PermissionError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        if args.pid is not None:
            print(f"Live process ABI audit: PID {res['pid']}")
            print(f"  Mapped DSOs:   {res['mapped_dso_count']}")
            print(f"  glibc-hwcaps:  {len(res['glibc_hwcaps_libs'])} lib(s)")
            print(f"  Wheel-bundled: {len(res['bundled_wheel_libs'])} lib(s)")
        else:
            print(f"ABI audit: {res['binary']}")
            print(f"  Resolved libs: {res['resolved_count']} (missing={len(res['missing_libraries'])})")
            if res["rpaths"]:
                print(f"  RPATH/RUNPATH: {', '.join(res['rpaths'])}")
        print(f"  ROCm:          {', '.join(res['rocm_generations']) or 'none'}")
        print(f"  CUDA:          {', '.join(res['cuda_versions']) or 'none'}")
        print(f"  Vulkan:        {', '.join(res['vulkan_libs']) or 'none'}")
        for issue in res["issues"]:
            print(f"  [FAIL] {issue}")
        print(f"Result: {'PASS' if res['passed'] else 'FAIL'}")
    return 0 if res["passed"] else 1


def _cmd_gate(args: argparse.Namespace) -> int:
    spec = load_tuple(Path(args.tuple_path))
    report = collect_system_report()
    topo = probe_topology()
    rb = inspect_rollback_status()
    binaries = [Path(b) for b in (args.binary or [])]
    res = evaluate_qualification_gate(
        report=report,
        tuple_spec=spec,
        topology=topo,
        rollback_status=rb,
        binary_paths=binaries,
        require_rollback=not args.no_require_rollback,
        fail_on_pcie_degraded=args.strict_pcie,
    )
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"SmoothLLM Qualification Gate: {res['tuple_id']} (tier={res['tier']})")
        for chk in res["checks"]:
            marker = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}[chk["status"]]
            print(f"  [{marker}] {chk['name']}: {chk['detail']}")
        s = res["summary"]
        print(f"Result: {'PASS' if res['passed'] else 'FAIL'} (pass={s['pass']}, warn={s['warn']}, fail={s['fail']})")
    return 0 if res["passed"] else 1


def _cmd_matrix(args: argparse.Namespace) -> int:
    md = render_support_matrix(Path(args.tuples_dir))
    if args.output:
        Path(args.output).write_text(md, encoding="utf-8")
    else:
        print(md, end="")
    return 0


def _cmd_apt_status(args: argparse.Namespace) -> int:
    status = inspect_apt_config()
    if args.json:
        print(json.dumps(status, indent=2))
    else:
        print("SmoothLLM APT Configuration Status")
        print(f"  Pin files: {', '.join(status['pin_files']) or 'none'}")
        for src in status["sources"]:
            krs = ", ".join(
                f"{k['path']} ({'ok' if k['exists'] else 'MISSING'})"
                for k in src["keyrings"]
            )
            print(f"  Source:    {src['file']} -> {krs or 'no Signed-By'}")
        for issue in status["issues"]:
            print(f"  [FAIL] {issue}")
        print(f"Result: {'HEALTHY' if status['healthy'] else 'UNHEALTHY'}")
    return 0 if status["healthy"] else 1


def _cmd_runtime_manifest(args: argparse.Namespace) -> int:
    manifest = build_runtime_manifest()
    text = json.dumps(manifest, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


def _cmd_manifest(args: argparse.Namespace) -> int:
    report = collect_system_report()
    is_idle, idle_reasons = check_host_idle(report)
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "tool_version": __version__,
        "host_idle": is_idle,
        "idle_warnings": idle_reasons,
        "system": report,
    }
    if args.model:
        model_path = Path(args.model)
        if not model_path.is_file():
            print(f"error: model file not found: {model_path}", file=sys.stderr)
            return 2
        manifest["model"] = {
            "path": str(model_path.resolve()),
            "size_bytes": model_path.stat().st_size,
            "sha256": _sha256_file(model_path),
        }
    text = json.dumps(manifest, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoothllm-diag",
        description="SmoothLLM hardware, driver, tuple, and rollback diagnostics CLI.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspect hardware, kernel, drivers, and runtimes")
    p_inspect.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_inspect.set_defaults(func=_cmd_inspect)

    p_tuple = sub.add_parser("tuple", help="Qualified tuple operations")
    tuple_sub = p_tuple.add_subparsers(dest="tuple_cmd", required=True)
    p_verify = tuple_sub.add_parser("verify", help="Verify live system against a tuple manifest")
    p_verify.add_argument("tuple_path", help="Path to tuple JSON file")
    p_verify.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_verify.set_defaults(func=_cmd_tuple_verify)

    p_pins = tuple_sub.add_parser("render-pins", help="Render Debian APT preferences from a tuple manifest")
    p_pins.add_argument("tuple_path", help="Path to tuple JSON file")
    p_pins.add_argument("--output", "-o", help="Write preferences file instead of stdout")
    p_pins.set_defaults(func=_cmd_tuple_render_pins)

    p_rb = sub.add_parser("rollback", help="Kernel and tuple rollback status, snapshots, and planning")
    rb_sub = p_rb.add_subparsers(dest="rollback_cmd", required=True)
    p_rb_status = rb_sub.add_parser("status", help="Show installed kernels and rollback candidates")
    p_rb_status.add_argument("--snapshot-dir", help="Override snapshot directory")
    p_rb_status.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_rb_status.set_defaults(func=_cmd_rollback_status)

    p_rb_rec = rb_sub.add_parser("record", help="Record a last-known-good tuple snapshot")
    p_rb_rec.add_argument("tuple_path", help="Path to tuple JSON manifest")
    p_rb_rec.add_argument("--snapshot-dir", help="Override snapshot directory")
    p_rb_rec.add_argument("--force", action="store_true", help="Record even if verification fails")
    p_rb_rec.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_rb_rec.set_defaults(func=_cmd_rollback_record)

    p_rb_plan = rb_sub.add_parser("plan", help="Generate a non-destructive rollback plan")
    p_rb_plan.add_argument("--target-kernel", help="Explicit target kernel release")
    p_rb_plan.add_argument("--snapshot-dir", help="Override snapshot directory")
    p_rb_plan.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_rb_plan.set_defaults(func=_cmd_rollback_plan)

    p_prof = sub.add_parser("profile", help="List or switch packaged SmoothLLM TuneD profiles")
    prof_sub = p_prof.add_subparsers(dest="profile_cmd", required=True)
    p_prof_list = prof_sub.add_parser("list", help="List available SmoothLLM TuneD profiles")
    p_prof_list.add_argument("--profile-dir", help="Override profile search directory")
    p_prof_list.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_prof_list.set_defaults(func=_cmd_profile_list)

    p_prof_sel = prof_sub.add_parser("select", help="Select a packaged SmoothLLM TuneD profile")
    p_prof_sel.add_argument("name", help="Profile name (e.g. smoothllm-general)")
    p_prof_sel.add_argument("--profile-dir", help="Override profile search directory")
    p_prof_sel.add_argument("--dry-run", action="store_true", help="Show command without applying")
    p_prof_sel.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_prof_sel.set_defaults(func=_cmd_profile_select)

    p_rec = sub.add_parser("recommend", help="Recommend candidate tuples and packages for detected hardware")
    p_rec.add_argument("--packages", action="store_true", help="Print recommended channel and runtime packages one per line")
    p_rec.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_rec.set_defaults(func=_cmd_recommend)

    p_topo = sub.add_parser("topology", help="Inspect PCIe, NUMA, GPU locality, and NVMe storage topology")
    p_topo.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_topo.set_defaults(func=_cmd_topology)

    p_inventory = sub.add_parser("inventory", help="Report managed-inference host and PCI devices as JSON")
    p_inventory.add_argument("--json", action="store_true", help="Output machine-readable JSON (default)")
    p_inventory.set_defaults(func=_cmd_inventory)

    p_abi = sub.add_parser("abi", help="Audit an ELF binary or running PID for missing libs or mixed runtimes")
    p_abi.add_argument("binary", nargs="?", help="Path to ELF binary (e.g. llama-cli, llama-bench)")
    p_abi.add_argument("--pid", type=int, help="Running process PID to inspect via /proc/<pid>/maps")
    p_abi.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_abi.set_defaults(func=_cmd_abi)

    p_gate = sub.add_parser("gate", help="Run unified release qualification gate (tuple + topology + rollback + ABI)")
    p_gate.add_argument("tuple_path", help="Path to tuple JSON manifest")
    p_gate.add_argument("--binary", action="append", help="ELF binary to ABI-audit (may be repeated)")
    p_gate.add_argument("--no-require-rollback", action="store_true", help="Warn instead of fail if no fallback kernel exists")
    p_gate.add_argument("--strict-pcie", action="store_true", help="Fail if any GPU PCIe link is degraded")
    p_gate.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_gate.set_defaults(func=_cmd_gate)

    p_mat = sub.add_parser("matrix", help="Render Markdown hardware/runtime support matrix from tuple manifests")
    p_mat.add_argument("--tuples-dir", default="tuples", help="Directory containing tuple JSON manifests")
    p_mat.add_argument("--output", "-o", help="Write Markdown matrix to file instead of stdout")
    p_mat.set_defaults(func=_cmd_matrix)

    p_apt = sub.add_parser("apt", help="Inspect SmoothLLM APT sources, pins, and GPG keyrings")
    apt_sub = p_apt.add_subparsers(dest="apt_cmd", required=True)
    p_apt_status = apt_sub.add_parser("status", help="Check APT sources, pins, and Signed-By keyrings")
    p_apt_status.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_apt_status.set_defaults(func=_cmd_apt_status)

    p_manifest = sub.add_parser("manifest", help="Export a reproducible benchmark environment manifest")
    p_manifest.add_argument("--model", help="Optional model file path to include size and SHA-256")
    p_manifest.add_argument("--output", "-o", help="Write JSON manifest to file instead of stdout")
    p_manifest.set_defaults(func=_cmd_manifest)

    p_rm = sub.add_parser("runtime-manifest", help="Export an immutable, SHA-256 fingerprinted driver/runtime manifest")
    p_rm.add_argument("--output", "-o", help="Write JSON manifest to file instead of stdout")
    p_rm.set_defaults(func=_cmd_runtime_manifest)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
