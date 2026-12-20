"""CLI entry point for smoothllm-power (WoL diagnostics, enablement, and idle-sleep daemon)."""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import time
from pathlib import Path

from smoothllm import __version__
from smoothllm.gpu_power import (
    DEFAULT_GPU_CAP_STATE_PATH,
    DEFAULT_GPU_OD_STATE_PATH,
    apply_amd_overdrive_caps,
    apply_gpu_power_caps,
    parse_gpu_cap_specs,
    probe_amd_overdrive,
    probe_gpu_power_caps,
    restore_amd_overdrive_caps,
    restore_gpu_power_caps,
)
from smoothllm.power import (
    AMD_DPM_POLICIES,
    DEFAULT_POWER_CONFIG_PATH,
    IdleSleepTracker,
    PowerConfig,
    apply_amd_dpm_policy,
    apply_persisted_gpu_settings,
    enable_wol,
    evaluate_sleep_eligibility,
    execute_suspend_with_hooks,
    probe_power_status,
    read_amd_dpm_state,
    restore_amd_dpm_state,
    save_power_config,
)
from smoothllm.system import collect_sleep_eligibility_report


def _cmd_status(args: argparse.Namespace) -> int:
    status = probe_power_status()
    if args.json:
        print(json.dumps(status, indent=2))
    else:
        print(f"SmoothLLM Power & Wake-on-LAN Status (v{__version__})")
        print(f"  WoL ready:     {'yes' if status['wol_ready'] else 'NO'}")
        print(f"  Armed NICs:    {', '.join(status['wol_armed_interfaces']) or 'none'}")
        slp = status["sleep"]
        print(
            f"  Suspend:       {'supported' if slp['suspend_supported'] else 'unsupported'} "
            f"(states={', '.join(slp['supported_states']) or 'none'}, "
            f"mem_sleep={slp['mem_sleep_mode'] or '?'})"
        )
        if slp.get("nvidia_preserve_vram") is not None:
            print(
                f"  NVIDIA VRAM:   preserve across suspend="
                f"{'enabled' if slp['nvidia_preserve_vram'] else 'DISABLED'}"
            )
        print(f"  Inhibitors:    {len(slp['sleep_inhibitors'])}")
        for iface in status["interfaces"]:
            print(
                f"    - {iface['interface']}: MAC={iface['mac']} state={iface['operstate']} "
                f"wol={iface['wol_mode'] or '?'} (supports={iface['supports_wol'] or '?'}) "
                f"pci_wakeup={iface['pci_wakeup'] or '?'}"
            )
    return 0


def _cmd_enable_wol(args: argparse.Namespace) -> int:
    try:
        res = enable_wol(interface=args.interface, dry_run=args.dry_run)
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        for act in res["actions"]:
            if act["dry_run"]:
                print(
                    f"[dry-run] {act['interface']}: {' '.join(act['command'])} "
                    f"&& echo enabled > {act['wakeup_path']}"
                )
            else:
                print(
                    f"Armed WoL on {act['interface']} "
                    f"(pci_wakeup_enabled={act['pci_wakeup_enabled']})"
                )
    return 0


def _cmd_check_idle(args: argparse.Namespace) -> int:
    cfg = PowerConfig.from_file(Path(args.config))
    report = collect_sleep_eligibility_report()
    pstatus = probe_power_status()
    res = evaluate_sleep_eligibility(cfg, report, pstatus)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"Sleep eligible: {'YES' if res['eligible'] else 'NO'}")
        for blocker in res["blockers"]:
            print(f"  - blocked: {blocker}")
    return 0 if res["eligible"] else 1


def _cmd_sleep_daemon(args: argparse.Namespace) -> int:
    cfg = PowerConfig.from_file(Path(args.config))
    if args.idle_timeout is not None:
        cfg.idle_timeout_s = args.idle_timeout
    if args.poll_interval is not None:
        cfg.poll_interval_s = args.poll_interval

    tracker = IdleSleepTracker(idle_timeout_s=cfg.idle_timeout_s)
    running = True

    def _stop(_signum: int, _frame: object) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    print(
        f"smoothllm-power sleep-daemon {__version__} started "
        f"(idle_timeout={cfg.idle_timeout_s}s, poll={cfg.poll_interval_s}s, "
        f"require_wol={cfg.require_wol_armed}, dry_run={args.dry_run})",
        file=sys.stderr,
        flush=True,
    )

    if not args.dry_run and (cfg.gpu_power_caps_w or cfg.gpu_od_caps):
        applied_boot = apply_persisted_gpu_settings(cfg)
        print(
            f"Applied persisted GPU settings on startup: "
            f"power_caps={bool(applied_boot.get('gpu_power_caps_applied'))}, "
            f"od_caps={bool(applied_boot.get('gpu_od_caps_applied'))}",
            file=sys.stderr,
            flush=True,
        )

    while running:
        report = collect_sleep_eligibility_report()
        pstatus = probe_power_status()
        elig = evaluate_sleep_eligibility(cfg, report, pstatus)
        should_sleep, idle_s = tracker.update(elig["eligible"])

        if should_sleep:
            if args.dry_run:
                res = execute_suspend_with_hooks(cfg, dry_run=True)
                print(
                    f"[dry-run] host idle for {idle_s:.0f}s >= {cfg.idle_timeout_s}s; "
                    f"would stop {res['active_services_to_stop']} and run: {' '.join(cfg.sleep_command)}",
                    file=sys.stderr,
                    flush=True,
                )
                tracker.reset()
            else:
                print(
                    f"Host idle for {idle_s:.0f}s; suspending via: {' '.join(cfg.sleep_command)} "
                    f"(pre-sleep stop list: {cfg.stop_services_before_sleep})",
                    file=sys.stderr,
                    flush=True,
                )
                tracker.reset()
                try:
                    res = execute_suspend_with_hooks(cfg, dry_run=False)
                    timings = res.get("resume_timings_s") or {}
                    timing_str = ", ".join(f"{k}={v}s" for k, v in timings.items())
                    print(
                        f"Resumed from suspend (rc={res['sleep_returncode']}, "
                        f"stopped={res['stopped_services']}, restarted={res['restarted_services']}, "
                        f"errors={res['restart_errors']}, timings=[{timing_str}])",
                        file=sys.stderr,
                        flush=True,
                    )
                except RuntimeError as exc:
                    print(f"Suspend aborted: {exc}", file=sys.stderr, flush=True)
                # After waking back up, reset idle timer cleanly
                tracker.reset()
        elif not elig["eligible"] and args.verbose:
            print(
                f"Sleep blocked: {'; '.join(elig['blockers'])}",
                file=sys.stderr,
                flush=True,
            )

        if args.once:
            break
        time.sleep(cfg.poll_interval_s)

    return 0


def _cmd_dpm_policy(args: argparse.Namespace) -> int:
    state_path = Path(args.state_file) if args.state_file else None
    if args.action == "status":
        res = {
            "amd_dpm_state": read_amd_dpm_state(),
            "supported_policies": sorted(AMD_DPM_POLICIES),
        }
        print(json.dumps(res, indent=2))
        return 0
    if args.action == "restore":
        res = restore_amd_dpm_state(state_path=state_path)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1
    try:
        res = apply_amd_dpm_policy(policy=args.action, state_path=state_path)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_gpu_cap(args: argparse.Namespace) -> int:
    state_path = Path(args.state_file) if args.state_file else DEFAULT_GPU_CAP_STATE_PATH
    if args.action == "status":
        devices = probe_gpu_power_caps()
        cfg = PowerConfig.from_file(Path(args.config))
        payload = {
            "devices": devices,
            "persisted_caps_w": dict(cfg.gpu_power_caps_w),
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"SmoothLLM GPU Power Caps (v{__version__})")
            if not devices:
                print("  No GPUs detected.")
            for d in devices:
                cap = f"{d['current_cap_w']:.0f}W" if d.get("current_cap_w") is not None else "n/a"
                draw = f"{d['current_draw_w']:.1f}W" if d.get("current_draw_w") is not None else "n/a"
                default = f"{d['default_cap_w']:.0f}W" if d.get("default_cap_w") is not None else "?"
                lo = f"{d['min_cap_w']:.0f}W" if d.get("min_cap_w") is not None else "?"
                hi = f"{d['max_cap_w']:.0f}W" if d.get("max_cap_w") is not None else "?"
                card_str = f" ({d['card']})" if d.get("card") else ""
                arch_str = d.get("arch") or "unknown"
                status_str = d.get("control_method") or "unsupported"
                print(
                    f"  - {d['device_id']}{card_str} [{d['vendor']}/{arch_str}]: "
                    f"cap={cap} (default={default}, range={lo}..{hi}), draw={draw}, method={status_str}"
                )
            if cfg.gpu_power_caps_w:
                pairs = ", ".join(f"{k}={v:g}W" for k, v in sorted(cfg.gpu_power_caps_w.items()))
                print(f"  Persisted in {args.config}: {pairs}")
        return 0

    if args.action == "restore":
        try:
            res = restore_gpu_power_caps(
                targets=args.specs or None,
                use_hardware_default=args.default,
                state_path=state_path,
                dry_run=args.dry_run,
            )
        except (ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if args.persist and not args.dry_run and res.get("ok"):
            cfg = PowerConfig.from_file(Path(args.config))
            if args.specs:
                for sel in args.specs:
                    cfg.gpu_power_caps_w.pop(sel.strip().lower(), None)
                for item in res.get("restored", []):
                    cfg.gpu_power_caps_w.pop(str(item["device_id"]).lower(), None)
            else:
                cfg.gpu_power_caps_w = {}
            save_power_config(cfg, path=Path(args.config))
            res["persisted_config"] = str(args.config)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1

    # action == "set"
    if not args.specs:
        print(
            "error: 'set' requires at least one TARGET=WATTS spec (e.g. gfx1100=210 gfx906=170)",
            file=sys.stderr,
        )
        return 2
    try:
        caps = parse_gpu_cap_specs(args.specs)
        res = apply_gpu_power_caps(
            caps,
            state_path=state_path,
            dry_run=args.dry_run,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.persist and not args.dry_run and res.get("ok"):
        cfg = PowerConfig.from_file(Path(args.config))
        cfg.gpu_power_caps_w.update(res["resolved_caps_w"])
        save_power_config(cfg, path=Path(args.config))
        res["persisted_config"] = str(args.config)

    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_gpu_clock(args: argparse.Namespace) -> int:
    state_path = Path(args.state_file) if args.state_file else DEFAULT_GPU_OD_STATE_PATH
    if args.action == "status":
        devices = probe_amd_overdrive()
        cfg = PowerConfig.from_file(Path(args.config))
        payload = {
            "devices": devices,
            "persisted_od_caps": {k: dict(v) for k, v in cfg.gpu_od_caps.items()},
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"SmoothLLM AMD GPU OverDrive Clocks & Voltage (v{__version__})")
            if not devices:
                print("  No AMD GPUs detected.")
            for d in devices:
                card_str = f" ({d['card']})" if d.get("card") else ""
                arch_str = d.get("arch") or "unknown"
                if not d.get("supported"):
                    print(
                        f"  - {d['device_id']}{card_str} [amd/{arch_str}]: "
                        f"OverDrive unavailable (method={d.get('control_method')}; "
                        "set amdgpu.ppfeaturemask=0xffffffff in kernel cmdline)"
                    )
                    continue
                sclk_cur = (
                    f"{d['current_max_sclk_mhz']}MHz" if d.get("current_max_sclk_mhz") is not None else "n/a"
                )
                sclk_lo = f"{d['sclk_range_min_mhz']}" if d.get("sclk_range_min_mhz") is not None else "?"
                sclk_hi = f"{d['sclk_range_max_mhz']}" if d.get("sclk_range_max_mhz") is not None else "?"
                vo_cur = (
                    f"{d['current_voltage_offset_mv']}mV"
                    if d.get("current_voltage_offset_mv") is not None
                    else "n/a"
                )
                vo_lo = f"{d['voltage_offset_min_mv']}" if d.get("voltage_offset_min_mv") is not None else "?"
                vo_hi = f"{d['voltage_offset_max_mv']}" if d.get("voltage_offset_max_mv") is not None else "?"
                print(
                    f"  - {d['device_id']}{card_str} [amd/{arch_str}]: "
                    f"max_sclk={sclk_cur} (range={sclk_lo}..{sclk_hi}MHz), "
                    f"voltage_offset={vo_cur} (range={vo_lo}..{vo_hi}mV)"
                )
            if cfg.gpu_od_caps:
                parts = []
                for k, v in sorted(cfg.gpu_od_caps.items()):
                    kv = ", ".join(f"{fk}={fv}" for fk, fv in sorted(v.items()))
                    parts.append(f"{k}=({kv})")
                print(f"  Persisted in {args.config}: {'; '.join(parts)}")
        return 0

    if args.action == "restore":
        try:
            res = restore_amd_overdrive_caps(
                targets=args.targets or None,
                state_path=state_path,
                dry_run=args.dry_run,
            )
        except (ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if args.persist and not args.dry_run and res.get("ok"):
            cfg = PowerConfig.from_file(Path(args.config))
            if args.targets:
                for sel in args.targets:
                    cfg.gpu_od_caps.pop(sel.strip().lower(), None)
                for item in res.get("restored", []):
                    cfg.gpu_od_caps.pop(str(item["device_id"]).lower(), None)
            else:
                cfg.gpu_od_caps = {}
            save_power_config(cfg, path=Path(args.config))
            res["persisted_config"] = str(args.config)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1

    # action == "set"
    spec: dict[str, int] = {}
    if args.sclk_mhz is not None:
        spec["max_sclk_mhz"] = int(args.sclk_mhz)
    if args.voltage_offset_mv is not None:
        spec["voltage_offset_mv"] = int(args.voltage_offset_mv)
    if not spec:
        print(
            "error: 'set' requires --sclk-mhz and/or --voltage-offset-mv",
            file=sys.stderr,
        )
        return 2

    targets = args.targets if args.targets else ["all"]
    od_caps = {t: dict(spec) for t in targets}
    try:
        res = apply_amd_overdrive_caps(
            od_caps,
            state_path=state_path,
            dry_run=args.dry_run,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.persist and not args.dry_run and res.get("ok"):
        cfg = PowerConfig.from_file(Path(args.config))
        for bdf, resolved_spec in res["resolved_od_caps"].items():
            merged = dict(cfg.gpu_od_caps.get(bdf, {}))
            merged.update(resolved_spec)
            cfg.gpu_od_caps[bdf] = merged
        save_power_config(cfg, path=Path(args.config))
        res["persisted_config"] = str(args.config)

    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def _cmd_apply_persisted(args: argparse.Namespace) -> int:
    cfg = PowerConfig.from_file(Path(args.config))
    res = apply_persisted_gpu_settings(cfg)
    if args.json:
        print(json.dumps(res, indent=2))
    cap_res = res.get("gpu_power_caps_applied")
    od_res = res.get("gpu_od_caps_applied")
    ok = (cap_res is None or bool(cap_res.get("ok"))) and (od_res is None or bool(od_res.get("ok")))
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoothllm-power",
        description="SmoothLLM Wake-on-LAN diagnostics, enablement, and idle auto-sleep daemon.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_st = sub.add_parser("status", help="Show physical NIC WoL state and suspend readiness")
    p_st.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_st.set_defaults(func=_cmd_status)

    p_en = sub.add_parser("enable-wol", help="Arm WoL MagicPacket (wol g) and PCI wakeup")
    p_en.add_argument("--interface", help="Specific NIC name (defaults to all physical Ethernet NICs)")
    p_en.add_argument("--dry-run", action="store_true", help="Print commands without applying")
    p_en.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_en.set_defaults(func=_cmd_enable_wol)

    p_chk = sub.add_parser("check-idle", help="Evaluate whether the host is currently eligible to sleep")
    p_chk.add_argument("--config", default=str(DEFAULT_POWER_CONFIG_PATH), help="Path to power.json")
    p_chk.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_chk.set_defaults(func=_cmd_check_idle)

    p_dm = sub.add_parser("sleep-daemon", help="Run continuous idle-monitoring auto-sleep daemon")
    p_dm.add_argument("--config", default=str(DEFAULT_POWER_CONFIG_PATH), help="Path to power.json")
    p_dm.add_argument("--idle-timeout", type=int, help="Override idle timeout in seconds")
    p_dm.add_argument("--poll-interval", type=int, help="Override poll interval in seconds")
    p_dm.add_argument("--dry-run", action="store_true", help="Log suspend decisions without suspending")
    p_dm.add_argument("--once", action="store_true", help="Run a single poll iteration and exit")
    p_dm.add_argument("--verbose", action="store_true", help="Log sleep blockers on each poll")
    p_dm.set_defaults(func=_cmd_sleep_daemon)

    p_dpm = sub.add_parser(
        "dpm-policy",
        help="Inspect, apply, or restore AMD GPU DPM/profile policy (compute_auto default, layer_split_high opt-in for Vulkan)",
    )
    p_dpm.add_argument(
        "action",
        choices=("status", "compute_auto", "layer_split_high", "restore"),
        help="Policy to apply, 'status' to inspect, or 'restore' to revert saved card state",
    )
    p_dpm.add_argument(
        "--state-file",
        default="/run/smoothllm/amd-dpm-state.json",
        help="Path to persist/read saved per-card DPM state (default: /run/smoothllm/amd-dpm-state.json)",
    )
    p_dpm.set_defaults(func=_cmd_dpm_policy)

    p_cap = sub.add_parser(
        "gpu-cap",
        help="Inspect, set, or restore per-GPU wattage limits (e.g. gfx1100=210 gfx906=170)",
    )
    p_cap.add_argument(
        "action",
        choices=("status", "set", "restore"),
        help="Action to perform on GPU power caps",
    )
    p_cap.add_argument(
        "specs",
        nargs="*",
        help="TARGET=WATTS pairs for 'set' (e.g. gfx1100=210 gfx906=170 or 0000:03:00.0=210), or targets for 'restore'",
    )
    p_cap.add_argument(
        "--persist",
        action="store_true",
        help="Persist resolved caps into power.json so they re-apply on S3 resume",
    )
    p_cap.add_argument(
        "--default",
        action="store_true",
        help="For 'restore': revert to hardware/VBIOS default cap instead of last saved cap",
    )
    p_cap.add_argument("--dry-run", action="store_true", help="Validate bounds and show planned changes without writing")
    p_cap.add_argument("--json", action="store_true", help="Output machine-readable JSON (status)")
    p_cap.add_argument("--config", default=str(DEFAULT_POWER_CONFIG_PATH), help="Path to power.json")
    p_cap.add_argument(
        "--state-file",
        default=str(DEFAULT_GPU_CAP_STATE_PATH),
        help=f"Path to saved pre-change GPU cap state (default: {DEFAULT_GPU_CAP_STATE_PATH})",
    )
    p_cap.set_defaults(func=_cmd_gpu_cap)

    p_clk = sub.add_parser(
        "gpu-clock",
        help="Inspect, cap, or restore AMD GPU OverDrive SCLK ceiling and undervolt (requires amdgpu.ppfeaturemask=0xffffffff)",
    )
    p_clk.add_argument(
        "action",
        choices=("status", "set", "restore"),
        help="Action to perform on AMD GPU OverDrive SCLK/voltage offset",
    )
    p_clk.add_argument(
        "targets",
        nargs="*",
        help="Optional GPU selectors (e.g. gfx1100, card0, 0000:03:00.0; defaults to all supported AMD GPUs)",
    )
    p_clk.add_argument(
        "--sclk-mhz",
        type=int,
        help="Maximum SCLK ceiling in MHz (must be <= stock max; underclock/cap only)",
    )
    p_clk.add_argument(
        "--voltage-offset-mv",
        type=int,
        help="VDDGFX voltage offset in mV (must be <= 0, e.g. -30)",
    )
    p_clk.add_argument(
        "--persist",
        action="store_true",
        help="Persist resolved OverDrive caps into power.json so they re-apply on boot and S3 resume",
    )
    p_clk.add_argument("--dry-run", action="store_true", help="Validate bounds and show planned changes without writing")
    p_clk.add_argument("--json", action="store_true", help="Output machine-readable JSON (status)")
    p_clk.add_argument("--config", default=str(DEFAULT_POWER_CONFIG_PATH), help="Path to power.json")
    p_clk.add_argument(
        "--state-file",
        default=str(DEFAULT_GPU_OD_STATE_PATH),
        help=f"Path to saved pre-change GPU OverDrive state (default: {DEFAULT_GPU_OD_STATE_PATH})",
    )
    p_clk.set_defaults(func=_cmd_gpu_clock)

    p_app = sub.add_parser(
        "apply-persisted",
        help="Re-apply persisted GPU power caps and AMD OverDrive settings from power.json",
    )
    p_app.add_argument("--config", default=str(DEFAULT_POWER_CONFIG_PATH), help="Path to power.json")
    p_app.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_app.set_defaults(func=_cmd_apply_persisted)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
