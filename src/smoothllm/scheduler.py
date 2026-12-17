"""Cooperative per-device scheduler, admission control, lifecycle manager, and sleep inhibitor.

Implements ADR-0004:
- Per-device VRAM admission by stable PCI BDF (never aggregate-only comparison, never treating unknown
  VRAM as zero or infinite)
- Structured conflict reports with bottleneck device(s), blocking deployments, and safe alternatives
- Deployment state machine with duplicate-start locks and graceful drain
- Ordered start/stop of smoothllm-deploy@<id>.service and smoothllm-aimee-native@<id>.service
- Timezone-aware (IANA ZoneInfo, DST-safe) schedule evaluation with missed-event and preemption policies
- Unified sleep inhibition state file (/run/smoothllm/sleep-inhibit.json) for smoothllm-sleepd
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from smoothllm.adapters.base import (
    DeploymentIntent,
    EngineRegistry,
    HostInventory,
    ModelRecord,
    ResourcePlan,
)
from smoothllm.hostctl import HostCtlClient
from smoothllm.state import StateStore, utc_now_iso

DEFAULT_SLEEP_INHIBIT_PATH = Path("/run/smoothllm/sleep-inhibit.json")
DEFAULT_SCHEDULE_LEAD_MARGIN_S = 300


@dataclass(frozen=True)
class AdmissionResult:
    admitted: bool
    per_device_check: tuple[dict[str, Any], ...]
    bottlenecks: tuple[dict[str, Any], ...]
    blocking_deployments: tuple[dict[str, Any], ...]
    alternatives: tuple[str, ...]
    host_ram_ok: bool
    staging_disk_ok: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "admitted": self.admitted,
            "per_device_check": list(self.per_device_check),
            "bottlenecks": list(self.bottlenecks),
            "blocking_deployments": list(self.blocking_deployments),
            "alternatives": list(self.alternatives),
            "host_ram_ok": self.host_ram_ok,
            "staging_disk_ok": self.staging_disk_ok,
        }


def evaluate_admission(
    store: StateStore,
    plan: ResourcePlan,
    host: HostInventory,
    *,
    deployment_id: str | None = None,
) -> AdmissionResult:
    """Evaluate per-device cooperative admission without silently oversubscribing."""
    dev_map = host.devices_by_id()
    active_res = store.list_active_reservations(exclude_deployment_id=deployment_id)

    reserved_by_dev: dict[str, int] = {}
    blockers_by_dev: dict[str, list[dict[str, Any]]] = {}
    for res in active_res:
        did = str(res["device_id"])
        reserved_by_dev[did] = reserved_by_dev.get(did, 0) + int(res["reserved_vram_bytes"])
        blockers_by_dev.setdefault(did, []).append(res)

    checks: list[dict[str, Any]] = []
    bottlenecks: list[dict[str, Any]] = []
    blocking_deps: dict[str, dict[str, Any]] = {}
    alternatives: list[str] = []

    for br in plan.per_device:
        dev = dev_map.get(br.device_id)
        existing_res = reserved_by_dev.get(br.device_id, 0)
        needed = br.total_vram_bytes

        if dev is None:
            bn = {
                "device_id": br.device_id,
                "reason": "device_not_found",
                "needed_bytes": needed,
                "available_bytes": 0,
                "shortfall_bytes": needed,
            }
            bottlenecks.append(bn)
            checks.append({"device_id": br.device_id, "ok": False, **bn})
            continue

        # Never treat missing/unknown VRAM telemetry as a valid admission budget!
        if dev.total_vram_bytes is None or dev.free_vram_bytes is None:
            bn = {
                "device_id": br.device_id,
                "reason": "unknown_vram_telemetry",
                "needed_bytes": needed,
                "available_bytes": None,
                "shortfall_bytes": None,
            }
            bottlenecks.append(bn)
            checks.append({"device_id": br.device_id, "ok": False, **bn})
            alternatives.append(
                f"Device {br.device_id} does not report reliable VRAM telemetry; select a device with measured VRAM."
            )
            continue

        # dev.free_vram_bytes already reflects unmanaged_used_bytes; subtract active cooperative reservations
        effective_avail = max(0, dev.free_vram_bytes - existing_res)
        ok = effective_avail >= needed
        entry = {
            "device_id": br.device_id,
            "ok": ok,
            "total_vram_bytes": dev.total_vram_bytes,
            "free_vram_bytes": dev.free_vram_bytes,
            "existing_reservations_bytes": existing_res,
            "available_for_admission_bytes": effective_avail,
            "needed_bytes": needed,
            "shortfall_bytes": max(0, needed - effective_avail),
        }
        checks.append(entry)
        if not ok:
            bottlenecks.append(
                {
                    "device_id": br.device_id,
                    "reason": "insufficient_vram",
                    "needed_bytes": needed,
                    "available_bytes": effective_avail,
                    "shortfall_bytes": needed - effective_avail,
                }
            )
            for b in blockers_by_dev.get(br.device_id, []):
                blocking_deps[b["deployment_id"]] = {
                    "deployment_id": b["deployment_id"],
                    "alias": b["deployment_alias"],
                    "priority": b["priority"],
                    "device_id": b["device_id"],
                    "reserved_vram_bytes": b["reserved_vram_bytes"],
                }

    host_ram_ok = True
    if host.available_ram_bytes is not None:
        reserved_ram = sum(int(r["reserved_ram_bytes"]) for r in active_res)
        avail_ram = max(0, host.available_ram_bytes - reserved_ram)
        if avail_ram < plan.host_ram_bytes:
            host_ram_ok = False
            bottlenecks.append(
                {
                    "device_id": "host_ram",
                    "reason": "insufficient_host_ram",
                    "needed_bytes": plan.host_ram_bytes,
                    "available_bytes": avail_ram,
                    "shortfall_bytes": plan.host_ram_bytes - avail_ram,
                }
            )

    staging_disk_ok = True
    if host.staging_free_disk_bytes is not None and plan.staging_disk_bytes > host.staging_free_disk_bytes:
        staging_disk_ok = False
        bottlenecks.append(
            {
                "device_id": "staging_disk",
                "reason": "insufficient_staging_disk",
                "needed_bytes": plan.staging_disk_bytes,
                "available_bytes": host.staging_free_disk_bytes,
                "shortfall_bytes": plan.staging_disk_bytes - host.staging_free_disk_bytes,
            }
        )

    sorted_blockers = sorted(blocking_deps.values(), key=lambda x: (x["priority"], x["alias"]))
    if bottlenecks:
        for b in sorted_blockers:
            alternatives.append(
                f"Drain lower-priority deployment '{b['alias']}' (priority {b['priority']}) "
                f"to free {b['reserved_vram_bytes'] // (1024 * 1024)} MiB on {b['device_id']}."
            )
        alternatives.append("Reduce max_num_seqs or max_tokens_per_seq to lower KV cache VRAM.")
        alternatives.append("Select a larger or multi-GPU device pool, or enable explicit offload.")

    admitted = len(bottlenecks) == 0 and host_ram_ok and staging_disk_ok
    return AdmissionResult(
        admitted=admitted,
        per_device_check=tuple(checks),
        bottlenecks=tuple(bottlenecks),
        blocking_deployments=tuple(sorted_blockers),
        alternatives=tuple(dict.fromkeys(alternatives)),
        host_ram_ok=host_ram_ok,
        staging_disk_ok=staging_disk_ok,
    )


def evaluate_schedule_window(
    schedule: dict[str, Any],
    *,
    now_utc: datetime | None = None,
    lead_margin_s: int = DEFAULT_SCHEDULE_LEAD_MARGIN_S,
) -> dict[str, Any]:
    """Deterministically evaluate a deployment schedule in its explicit IANA timezone (DST-safe)."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    tz_name = str(schedule.get("timezone") or "UTC")
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"invalid IANA timezone {tz_name!r}") from exc

    local_now = now.astimezone(tz)
    kind = str(schedule.get("kind") or "manual")
    enabled = bool(schedule.get("enabled", True))
    if not enabled or kind != "window":
        return {
            "schedule_id": schedule.get("id"),
            "kind": kind,
            "timezone": tz_name,
            "enabled": enabled,
            "in_window": False,
            "imminent": False,
            "action": "none",
            "local_time": local_now.isoformat(),
        }

    spec = schedule.get("spec") if isinstance(schedule.get("spec"), dict) else {}
    days = spec.get("days", [0, 1, 2, 3, 4, 5, 6])  # Monday=0 .. Sunday=6
    start_hhmm = str(spec.get("start") or "00:00")
    end_hhmm = str(spec.get("end") or "23:59")
    sh, sm = (int(x) for x in start_hhmm.split(":", 1))
    eh, em = (int(x) for x in end_hhmm.split(":", 1))

    start_dt = local_now.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end_dt = local_now.replace(hour=eh, minute=em, second=0, microsecond=0)
    if end_dt <= start_dt:
        end_dt = end_dt + timedelta(days=1)

    in_day = local_now.weekday() in days
    in_window = in_day and (start_dt <= local_now < end_dt)

    seconds_to_start: float | None = None
    imminent = False
    if in_day and local_now < start_dt:
        seconds_to_start = (start_dt - local_now).total_seconds()
        imminent = 0 <= seconds_to_start <= lead_margin_s

    missed_policy = str(schedule.get("missed_event_policy") or "skip")
    last_triggered = spec.get("last_triggered_date")
    today_str = local_now.date().isoformat()
    should_start = False
    if in_window:
        if last_triggered != today_str:
            # If we just entered within 60s, start; if later in window, respect missed_event_policy
            if (local_now - start_dt).total_seconds() <= 60 or missed_policy == "run_once_if_within_window":
                should_start = True

    return {
        "schedule_id": schedule.get("id"),
        "deployment_id": schedule.get("deployment_id"),
        "kind": kind,
        "timezone": tz_name,
        "enabled": True,
        "in_window": in_window,
        "imminent": imminent,
        "seconds_to_start": seconds_to_start,
        "should_start": should_start,
        "missed_event_policy": missed_policy,
        "preemption_policy": str(schedule.get("preemption_policy") or "never_preempt"),
        "local_time": local_now.isoformat(),
    }


def compute_sleep_inhibition(
    store: StateStore,
    *,
    lead_margin_s: int = DEFAULT_SCHEDULE_LEAD_MARGIN_S,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Compute unified sleep inhibition summary for smoothllm-sleepd (ADR-0004)."""
    reasons: list[str] = []
    active_ops = store.list_operations(active_only=True)
    for op in active_ops:
        if op["state"] in ("running", "cancelling"):
            reasons.append(f"active operation {op['id']} ({op['kind']} on {op['target_id']})")

    imminent_schedules: list[dict[str, Any]] = []
    for sched in store.list_schedules():
        if not sched["enabled"] or sched["kind"] != "window":
            continue
        ev = evaluate_schedule_window(sched, now_utc=now_utc, lead_margin_s=lead_margin_s)
        if ev["imminent"]:
            imminent_schedules.append(ev)
            reasons.append(
                f"scheduled deployment {sched['deployment_id']} starts within {int(ev['seconds_to_start'] or 0)}s"
            )

    # Ordered pre-sleep stop list (aimee-native bridges ALWAYS before upstream engines)
    # and selective post-wake restore list (only wake_policy == 'restore_on_wake')
    pre_sleep_bridges: list[str] = []
    pre_sleep_engines: list[str] = []
    restore_engines: list[str] = []
    restore_bridges: list[str] = []
    for dep in store.list_deployments():
        rt = dep.get("runtime") or {}
        is_live = rt.get("readiness") in ("starting", "ready", "draining")
        eng_unit = rt.get("systemd_unit") or f"smoothllm-deploy@{dep['id']}.service"
        bridge_unit = rt.get("aimee_native_unit") or ""
        if is_live:
            if bridge_unit:
                pre_sleep_bridges.append(bridge_unit)
            pre_sleep_engines.append(eng_unit)
            if dep.get("wake_policy") == "restore_on_wake":
                restore_engines.append(eng_unit)
                if bridge_unit:
                    restore_bridges.append(bridge_unit)

    return {
        "updated_at": utc_now_iso(),
        "inhibited": len(reasons) > 0,
        "reasons": reasons,
        "active_operation_ids": [o["id"] for o in active_ops],
        "imminent_schedules": imminent_schedules,
        "stop_order_before_sleep": [*pre_sleep_bridges, *pre_sleep_engines],
        "restore_order_on_wake": [*restore_engines, *restore_bridges],
    }


def write_sleep_inhibit_state(
    state: dict[str, Any],
    path: Path = DEFAULT_SLEEP_INHIBIT_PATH,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".sleep-inhibit-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(state, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


class DeploymentScheduler:
    """Coordinates deployment preview, admission, duplicate-safe lifecycle, and sleep inhibition."""

    def __init__(
        self,
        store: StateStore,
        registry: EngineRegistry,
        *,
        hostctl: HostCtlClient | None = None,
        sleep_inhibit_path: Path | None = None,
    ) -> None:
        self.store = store
        self.registry = registry
        self.hostctl = hostctl
        self.sleep_inhibit_path = sleep_inhibit_path
        self._locks_guard = threading.Lock()
        self._dep_locks: dict[str, threading.Lock] = {}

    def _lock_for(self, deployment_id: str) -> threading.Lock:
        with self._locks_guard:
            if deployment_id not in self._dep_locks:
                self._dep_locks[deployment_id] = threading.Lock()
            return self._dep_locks[deployment_id]

    def _sync_sleep_state(self) -> dict[str, Any]:
        state = compute_sleep_inhibition(self.store)
        if self.sleep_inhibit_path is not None:
            try:
                write_sleep_inhibit_state(state, self.sleep_inhibit_path)
            except OSError:
                pass
        return state

    def preview_deployment(
        self,
        intent: DeploymentIntent,
        model: ModelRecord,
        host: HostInventory,
    ) -> dict[str, Any]:
        """Non-mutating preview: resource plan + launch spec + per-device admission check."""
        adapter = self.registry.get(intent.engine_id)
        install = adapter.probe_installation(host)
        plan = adapter.estimate_resources(intent, model, host)
        spec = adapter.validate_and_render(intent, model, plan, install, host)
        admission = evaluate_admission(
            self.store,
            plan,
            host,
            deployment_id=intent.deployment_id,
        )
        return {
            "valid": spec.valid and admission.admitted,
            "installation": install.to_dict(),
            "resource_plan": plan.to_dict(),
            "launch_spec": spec.to_dict(),
            "admission": admission.to_dict(),
        }

    def start_deployment(
        self,
        deployment_id: str,
        host: HostInventory,
        *,
        actor: str = "system",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Admit and start a deployment with duplicate-start lock and ordered Aimee Native bridge start."""
        lock = self._lock_for(deployment_id)
        if not lock.acquire(blocking=False):
            raise RuntimeError(f"deployment {deployment_id!r} already has an in-flight start/stop operation")
        try:
            dep = self.store.get_deployment(deployment_id)
            if not dep:
                raise KeyError(f"deployment {deployment_id!r} not found")
            rt = dep.get("runtime") or {}
            if rt.get("readiness") in ("starting", "ready") and not dry_run:
                return {
                    "ok": True,
                    "already_running": True,
                    "deployment": dep,
                }

            model_dict = self.store.get_model(dep["model_id"])
            if not model_dict:
                raise KeyError(f"model {dep['model_id']!r} not found")
            model = ModelRecord.from_dict(model_dict)
            cfg = dict(dep.get("config") or {})
            cfg.update(
                {
                    "deployment_id": dep["id"],
                    "alias": dep["alias"],
                    "engine": dep["engine"],
                    "model_id": dep["model_id"],
                    "device_pool": dep["device_pool"],
                }
            )
            intent = DeploymentIntent.from_dict(cfg)
            preview = self.preview_deployment(intent, model, host)
            if not preview["launch_spec"]["valid"]:
                return {
                    "ok": False,
                    "error": "deployment validation failed",
                    **preview,
                }
            if not preview["admission"]["admitted"]:
                return {
                    "ok": False,
                    "error": "resource admission rejected",
                    **preview,
                }

            spec = preview["launch_spec"]
            plan = preview["resource_plan"]
            actions: list[dict[str, Any]] = []
            bridge = spec.get("aimee_native_bridge")

            if dry_run:
                actions.append({"action": "write_deployment_spec", "deployment_id": deployment_id})
                actions.append({"action": "systemctl", "subaction": "start", "unit": spec["systemd_unit"]})
                if bridge:
                    actions.append({"action": "systemctl", "subaction": "start", "unit": bridge["systemd_unit"]})
                return {"ok": True, "dry_run": True, "actions": actions, **preview}

            # Persist active reservations before launching
            per_dev_res: dict[str, tuple[int, int]] = {}
            n_devs = max(1, len(plan["per_device"]))
            ram_share = int(plan["host_ram_bytes"]) // n_devs
            for br in plan["per_device"]:
                per_dev_res[br["device_id"]] = (int(br["total_vram_bytes"]), ram_share)
            self.store.set_reservations(deployment_id, per_dev_res, lease_state="active")
            self.store.update_deployment_state(deployment_id, "starting")

            if self.hostctl and self.hostctl.is_available():
                write_res = self.hostctl.call(
                    {
                        "action": "write_deployment_spec",
                        "deployment_id": deployment_id,
                        "files": spec.get("config_files") or {},
                        "argv": spec["argv"],
                        "env": spec.get("env") or {},
                        "aimee_native": bridge,
                    }
                )
                actions.append(write_res)
                if not write_res.get("ok"):
                    self.store.release_reservations(deployment_id)
                    self.store.update_deployment_state(deployment_id, "failed")
                    self.store.update_deployment_runtime(
                        deployment_id,
                        readiness="failed",
                        last_error=str(write_res.get("error") or "failed to write deployment spec"),
                    )
                    return {"ok": False, "actions": actions, "deployment": self.store.get_deployment(deployment_id)}
                eng_res = self.hostctl.call(
                    {"action": "systemctl", "subaction": "start", "unit": spec["systemd_unit"]}
                )
                actions.append(eng_res)
                if not eng_res.get("ok"):
                    self.store.release_reservations(deployment_id)
                    self.store.update_deployment_state(deployment_id, "failed")
                    self.store.update_deployment_runtime(
                        deployment_id,
                        readiness="failed",
                        last_error=str(eng_res.get("stderr") or eng_res.get("error") or "start failed"),
                    )
                    return {"ok": False, "actions": actions, "deployment": self.store.get_deployment(deployment_id)}
                bridge_health = "ready" if bridge else "disabled"
                bridge_error = ""
                if bridge:
                    br_res = self.hostctl.call(
                        {"action": "systemctl", "subaction": "start", "unit": bridge["systemd_unit"]}
                    )
                    actions.append(br_res)
                    if not br_res.get("ok"):
                        bridge_health = "degraded"
                        bridge_error = str(
                            br_res.get("stderr")
                            or br_res.get("error")
                            or "aimee-native bridge start failed"
                        )
            else:
                bridge_health = "ready" if bridge else "disabled"
                bridge_error = ""

            self.store.update_deployment_state(deployment_id, "ready")
            self.store.update_deployment_runtime(
                deployment_id,
                readiness="ready",
                systemd_unit=spec["systemd_unit"],
                actual_vram_bytes=int(plan["total_vram_bytes"]),
                actual_ram_bytes=int(plan["host_ram_bytes"]),
                aimee_native_unit=bridge["systemd_unit"] if bridge else "",
                aimee_native_health=bridge_health,
                last_error=bridge_error,
            )
            self.store.record_audit_event(
                actor=actor,
                source="scheduler",
                action="deployment.start",
                target_id=deployment_id,
                outcome="ok",
                detail={"aimee_native": bool(bridge)},
            )
            self._sync_sleep_state()
            return {
                "ok": True,
                "dry_run": False,
                "actions": actions,
                "deployment": self.store.get_deployment(deployment_id),
                **preview,
            }
        finally:
            lock.release()

    def stop_deployment(
        self,
        deployment_id: str,
        *,
        drain: bool = True,
        actor: str = "system",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Gracefully drain and stop aimee-native bridge BEFORE upstream engine unit."""
        lock = self._lock_for(deployment_id)
        if not lock.acquire(blocking=False):
            raise RuntimeError(f"deployment {deployment_id!r} already has an in-flight start/stop operation")
        try:
            dep = self.store.get_deployment(deployment_id)
            if not dep:
                raise KeyError(f"deployment {deployment_id!r} not found")
            rt = dep.get("runtime") or {}
            eng_unit = rt.get("systemd_unit") or f"smoothllm-deploy@{deployment_id}.service"
            bridge_unit = rt.get("aimee_native_unit") or ""

            # Reverse dependency order (ADR-0004 & ADR-0007): stop bridge first, then engine
            stop_order = [u for u in (bridge_unit, eng_unit) if u]
            if dry_run:
                return {
                    "ok": True,
                    "dry_run": True,
                    "drain": drain,
                    "stop_order": stop_order,
                }

            if drain:
                self.store.update_deployment_state(deployment_id, "draining")
                self.store.update_deployment_runtime(deployment_id, readiness="draining")

            actions: list[dict[str, Any]] = []
            if self.hostctl and self.hostctl.is_available():
                for unit in stop_order:
                    actions.append(
                        self.hostctl.call({"action": "systemctl", "subaction": "stop", "unit": unit})
                    )

            self.store.release_reservations(deployment_id)
            self.store.update_deployment_state(deployment_id, "stopped")
            self.store.update_deployment_runtime(
                deployment_id,
                readiness="stopped",
                clear_pid=True,
                actual_vram_bytes=0,
                actual_ram_bytes=0,
                aimee_native_health="stopped" if bridge_unit else "disabled",
            )
            self.store.record_audit_event(
                actor=actor,
                source="scheduler",
                action="deployment.drain_stop" if drain else "deployment.stop",
                target_id=deployment_id,
                outcome="ok",
                detail={"stop_order": stop_order},
            )
            self._sync_sleep_state()
            return {
                "ok": True,
                "dry_run": False,
                "drain": drain,
                "stop_order": stop_order,
                "actions": actions,
                "deployment": self.store.get_deployment(deployment_id),
            }
        finally:
            lock.release()
