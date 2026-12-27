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
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from smoothllm.aimee import default_aimee_native_port
from smoothllm.adapters.base import (
    DeploymentIntent,
    EngineRegistry,
    HostInventory,
    ModelRecord,
    ResourcePlan,
    RuntimeInstance,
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


_LOG_SECRET_RE = re.compile(r"(?i)(authorization:\s*bearer\s+\S+|hf_[A-Za-z0-9]{8,}|smllm_[A-Za-z0-9_-]{8,})")


def evaluate_admission(
    store: StateStore,
    plan: ResourcePlan,
    host: HostInventory,
    *,
    deployment_id: str | None = None,
    mutex_group: str = "",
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

    clean_mutex = (mutex_group or "").strip()
    if clean_mutex:
        for other in store.list_deployments():
            if deployment_id and other["id"] == deployment_id:
                continue
            other_mutex = str(other.get("mutex_group") or (other.get("config") or {}).get("mutex_group") or "").strip()
            other_rt = other.get("runtime") or {}
            is_active = other_rt.get("readiness") in ("starting", "ready", "draining")
            if other_mutex == clean_mutex and is_active:
                bottlenecks.append(
                    {
                        "device_id": f"mutex:{clean_mutex}",
                        "reason": "mutex_group_conflict",
                        "mutex_group": clean_mutex,
                        "blocking_deployment_id": other["id"],
                        "blocking_alias": other["alias"],
                    }
                )
                blocking_deps[other["id"]] = {
                    "deployment_id": other["id"],
                    "alias": other["alias"],
                    "priority": int(other.get("priority", 50)),
                    "device_id": f"mutex:{clean_mutex}",
                    "reserved_vram_bytes": int(other_rt.get("actual_vram_bytes") or 0),
                }
                alternatives.append(
                    f"Drain deployment '{other['alias']}' in mutual-exclusion group '{clean_mutex}' or queue this deployment."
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
    restore_dependencies: dict[str, dict[str, str]] = {}
    watched_ports: set[int] = set()
    for dep in store.list_deployments():
        rt = dep.get("runtime") or {}
        cfg = dep.get("config") or {}
        is_live = rt.get("readiness") in ("starting", "ready", "draining", "degraded")
        eng_unit = rt.get("systemd_unit") or f"smoothllm-deploy@{dep['id']}.service"
        bridge_unit = rt.get("aimee_native_unit") or ""
        if is_live:
            if cfg.get("listen_port"):
                try:
                    watched_ports.add(int(cfg["listen_port"]))
                except (TypeError, ValueError):
                    pass
            an_cfg = cfg.get("aimee_native") if isinstance(cfg.get("aimee_native"), dict) else {}
            if an_cfg.get("enabled"):
                try:
                    watched_ports.add(int(an_cfg.get("listen_port") or default_aimee_native_port(int(cfg.get("listen_port") or 8000))))
                except (TypeError, ValueError):
                    pass
            if bridge_unit:
                pre_sleep_bridges.append(bridge_unit)
            pre_sleep_engines.append(eng_unit)
            if dep.get("wake_policy") == "restore_on_wake":
                restore_engines.append(eng_unit)
                if bridge_unit:
                    restore_bridges.append(bridge_unit)
                    try:
                        eng_port = int(cfg.get("listen_port") or 8000)
                    except (TypeError, ValueError):
                        eng_port = 8081
                    restore_dependencies[bridge_unit] = {
                        "upstream_unit": eng_unit,
                        "health_url": f"http://127.0.0.1:{eng_port}/health",
                    }

    return {
        "updated_at": utc_now_iso(),
        "inhibited": len(reasons) > 0,
        "reasons": reasons,
        "active_operation_ids": [o["id"] for o in active_ops],
        "imminent_schedules": imminent_schedules,
        "watched_ports": sorted(watched_ports),
        "stop_order_before_sleep": [*pre_sleep_bridges, *pre_sleep_engines],
        "restore_order_on_wake": [*restore_engines, *restore_bridges],
        "restore_dependencies": restore_dependencies,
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
        wait_upstream_ready_s: float = 0.0,
    ) -> None:
        self.store = store
        self.registry = registry
        self.hostctl = hostctl
        self.sleep_inhibit_path = sleep_inhibit_path
        self.wait_upstream_ready_s = max(0.0, float(wait_upstream_ready_s))
        self._locks_guard = threading.Lock()
        self._dep_locks: dict[str, threading.Lock] = {}

    def _lock_for(self, deployment_id: str) -> threading.Lock:
        with self._locks_guard:
            if deployment_id not in self._dep_locks:
                self._dep_locks[deployment_id] = threading.Lock()
            return self._dep_locks[deployment_id]

    def sync_sleep_state(self) -> dict[str, Any]:
        state = compute_sleep_inhibition(self.store)
        if self.sleep_inhibit_path is not None:
            try:
                write_sleep_inhibit_state(state, self.sleep_inhibit_path)
            except OSError:
                pass
        return state

    _sync_sleep_state = sync_sleep_state

    def preview_deployment(
        self,
        intent: DeploymentIntent,
        model: ModelRecord,
        host: HostInventory,
        *,
        mutex_group: str = "",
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
            mutex_group=mutex_group,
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
        queue_if_blocked: bool = False,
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
            mutex_group = str(dep.get("mutex_group") or cfg.get("mutex_group") or "").strip()
            intent = DeploymentIntent.from_dict(cfg)
            preview = self.preview_deployment(intent, model, host, mutex_group=mutex_group)
            if not preview["launch_spec"]["valid"]:
                return {
                    "ok": False,
                    "error": "deployment validation failed",
                    **preview,
                }
            if not preview["admission"]["admitted"]:
                if queue_if_blocked and not dry_run:
                    self.store.update_deployment_state(deployment_id, "queued")
                    self.store.update_deployment_runtime(
                        deployment_id,
                        readiness="queued",
                        last_error="Queued pending per-device resources or mutex group availability",
                    )
                    self._sync_sleep_state()
                    return {
                        "ok": False,
                        "queued": True,
                        "error": "resource admission rejected; deployment queued by priority",
                        "deployment": self.store.get_deployment(deployment_id),
                        **preview,
                    }
                return {
                    "ok": False,
                    "queued": False,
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
                if dep.get("startup_policy") == "startup":
                    actions.append(
                        self.hostctl.call({"action": "systemctl", "subaction": "enable", "unit": spec["systemd_unit"]})
                    )
                bridge_health = "ready" if bridge else "disabled"
                bridge_error = ""
                if bridge:
                    if self.wait_upstream_ready_s > 0 and spec.get("health_url"):
                        adapter = self.registry.get(dep["engine"])
                        deadline = time.monotonic() + self.wait_upstream_ready_s
                        while time.monotonic() < deadline:
                            tel = adapter.probe_runtime(
                                RuntimeInstance(
                                    deployment_id=deployment_id,
                                    systemd_unit=spec["systemd_unit"],
                                    health_url=str(spec["health_url"]),
                                    listen_port=int(intent.listen_port),
                                )
                            )
                            if tel.reachable:
                                break
                            time.sleep(0.1)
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

    def probe_deployment_health(self, deployment_id: str) -> dict[str, Any]:
        """Probe live engine and bound aimee-native bridge health via EngineAdapter.probe_runtime."""
        dep = self.store.get_deployment(deployment_id)
        if not dep:
            raise KeyError(f"deployment {deployment_id!r} not found")
        adapter = self.registry.get(dep["engine"])
        cfg = dep.get("config") or {}
        rt = dep.get("runtime") or {}
        port = int(cfg.get("listen_port") or 8000)
        an_cfg = cfg.get("aimee_native") if isinstance(cfg.get("aimee_native"), dict) else {}
        an_enabled = bool(an_cfg.get("enabled"))
        an_port = int(an_cfg.get("listen_port") or default_aimee_native_port(port))
        instance = RuntimeInstance(
            deployment_id=deployment_id,
            systemd_unit=rt.get("systemd_unit") or f"smoothllm-deploy@{deployment_id}.service",
            health_url=f"http://127.0.0.1:{port}/health",
            listen_port=port,
            aimee_native_unit=rt.get("aimee_native_unit") or (
                f"smoothllm-aimee-native@{deployment_id}.service" if an_enabled else ""
            ),
            aimee_native_health_url=f"http://127.0.0.1:{an_port}/health" if an_enabled else "",
        )
        telemetry = adapter.probe_runtime(instance)
        an_health = "disabled"
        if an_enabled:
            if telemetry.aimee_native_reachable:
                an_health = "ready"
            elif telemetry.aimee_native_status_code == 503:
                an_health = "fail_closed_503"
            else:
                an_health = "degraded" if telemetry.reachable else "stopped"
        updated_dep = self.store.update_deployment_runtime(
            deployment_id,
            readiness=telemetry.readiness,
            health_checked_at=utc_now_iso(),
            aimee_native_health=an_health,
            last_error="" if telemetry.readiness == "ready" else telemetry.detail,
        )
        return {
            "deployment_id": deployment_id,
            "telemetry": telemetry.to_dict(),
            "runtime": (updated_dep or {}).get("runtime"),
            "fail_closed_503": telemetry.aimee_native_status_code == 503,
        }

    def reconcile_schedules(
        self,
        host: HostInventory,
        *,
        now_utc: datetime | None = None,
        actor: str = "scheduler",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Evaluate enabled schedules, honor preemption policies, and refresh sleep-inhibit.json."""
        evaluations: list[dict[str, Any]] = []
        actions_taken: list[dict[str, Any]] = []

        for sched in self.store.list_schedules():
            if not sched["enabled"]:
                continue
            dep = self.store.get_deployment(sched["deployment_id"])
            if not dep:
                continue
            rt = dep.get("runtime") or {}
            is_live = rt.get("readiness") in ("starting", "ready")

            ev = evaluate_schedule_window(sched, now_utc=now_utc)
            evaluations.append(ev)

            should_launch = (sched["kind"] == "startup" and not is_live) or (
                sched["kind"] == "window" and bool(ev.get("should_start")) and not is_live
            )
            if not should_launch:
                continue

            res = self.start_deployment(dep["id"], host, actor=actor, dry_run=dry_run)
            if (
                not res.get("ok")
                and sched.get("preemption_policy") == "drain_lower_priority"
                and isinstance(res.get("admission"), dict)
            ):
                blockers = res["admission"].get("blocking_deployments") or []
                lower = [b for b in blockers if int(b.get("priority", 50)) < int(dep.get("priority", 50))]
                if lower and len(lower) == len(blockers):
                    drained: list[str] = []
                    for blk in lower:
                        self.stop_deployment(blk["deployment_id"], drain=True, actor=actor, dry_run=dry_run)
                        drained.append(blk["deployment_id"])
                    if not dry_run:
                        res = self.start_deployment(dep["id"], host, actor=actor, dry_run=False)
                    actions_taken.append(
                        {
                            "schedule_id": sched["id"],
                            "deployment_id": dep["id"],
                            "preempted": drained,
                            "started": bool(res.get("ok")),
                            "dry_run": dry_run,
                        }
                    )
                    continue

            if not dry_run and res.get("ok") and sched["kind"] == "window":
                spec_copy = dict(sched.get("spec") or {})
                local_iso = str(ev.get("local_time") or "")
                if len(local_iso) >= 10:
                    spec_copy["last_triggered_date"] = local_iso[:10]
                    self.store.save_schedule(
                        schedule_id=sched["id"],
                        deployment_id=sched["deployment_id"],
                        kind=sched["kind"],
                        spec=spec_copy,
                        timezone_name=sched["timezone"],
                        missed_event_policy=sched["missed_event_policy"],
                        preemption_policy=sched["preemption_policy"],
                        enabled=bool(sched["enabled"]),
                    )
            actions_taken.append(
                {
                    "schedule_id": sched["id"],
                    "deployment_id": dep["id"],
                    "preempted": [],
                    "started": bool(res.get("ok")),
                    "dry_run": dry_run,
                }
            )

        # Process priority queue: attempt to admit queued deployments highest-priority first
        queued_deps = [
            d
            for d in self.store.list_deployments()
            if d.get("desired_state") == "queued"
            and (d.get("runtime") or {}).get("readiness") not in ("starting", "ready")
        ]
        queued_deps.sort(key=lambda d: (-int(d.get("priority", 50)), str(d.get("created_at") or "")))
        for qdep in queued_deps:
            qres = self.start_deployment(qdep["id"], host, actor=actor, dry_run=dry_run)
            if qres.get("ok"):
                actions_taken.append(
                    {
                        "schedule_id": None,
                        "deployment_id": qdep["id"],
                        "reason": "priority_queue_admitted",
                        "priority": int(qdep.get("priority", 50)),
                        "preempted": [],
                        "started": True,
                        "dry_run": dry_run,
                    }
                )

        sleep_state = self.sync_sleep_state()
        return {
            "dry_run": dry_run,
            "evaluations": evaluations,
            "actions": actions_taken,
            "sleep_inhibition": sleep_state,
        }

    def restart_deployment(
        self,
        deployment_id: str,
        host: HostInventory,
        *,
        drain: bool = True,
        actor: str = "system",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Gracefully drain/stop and start a deployment with ordered Aimee Native lifecycle."""
        stop_res = self.stop_deployment(deployment_id, drain=drain, actor=actor, dry_run=dry_run)
        start_res = self.start_deployment(deployment_id, host, actor=actor, dry_run=dry_run)
        return {
            "ok": bool(stop_res.get("ok") and start_res.get("ok")),
            "dry_run": dry_run,
            "stop": stop_res,
            "start": start_res,
            "deployment": self.store.get_deployment(deployment_id),
        }

    def get_deployment_logs(
        self,
        deployment_id: str,
        *,
        lines: int = 100,
        include_bridge: bool = True,
    ) -> dict[str, Any]:
        """Retrieve redacted systemd journal logs for a deployment (and bound aimee-native bridge)."""
        dep = self.store.get_deployment(deployment_id)
        if not dep:
            raise KeyError(f"deployment {deployment_id!r} not found")
        rt = dep.get("runtime") or {}
        eng_unit = rt.get("systemd_unit") or f"smoothllm-deploy@{deployment_id}.service"
        bridge_unit = rt.get("aimee_native_unit") or ""
        n_lines = max(1, min(500, int(lines)))

        sections: list[str] = []
        units_queried = [eng_unit]
        if include_bridge and bridge_unit:
            units_queried.append(bridge_unit)

        if self.hostctl and self.hostctl.is_available():
            for unit in units_queried:
                res = self.hostctl.call({"action": "journal_logs", "unit": unit, "lines": n_lines})
                body = str(res.get("logs") or "")
                sections.append(f"=== {unit} ===\n{body}")
        else:
            for unit in units_queried:
                sections.append(
                    f"=== {unit} ===\n"
                    f"(journal logs unavailable: smoothllm-hostctl socket not active; readiness={rt.get('readiness', 'stopped')})"
                )

        combined = _LOG_SECRET_RE.sub("[REDACTED]", "\n".join(sections))
        return {
            "deployment_id": deployment_id,
            "units": units_queried,
            "redacted": True,
            "logs": combined,
        }

