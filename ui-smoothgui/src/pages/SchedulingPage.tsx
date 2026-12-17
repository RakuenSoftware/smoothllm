import React, { useState } from "react";
import {
  Badge,
  Button,
  ConfirmDialog,
  DataTable,
  EmptyState,
  Field,
  PageHeader,
  Panel,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api, ScheduleItem } from "../api";
import { ResourceMeter } from "../components/ResourceMeter";
import { formatPollStatus, usePolledResource } from "../hooks/usePolledResource";

export function SchedulingPage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(
    async () => {
      const [resources, schedules, deployments] = await Promise.all([
        api.schedulingResources(),
        api.schedules(),
        api.deployments(),
      ]);
      return { resources, schedules: schedules.schedules, deployments: deployments.deployments };
    },
    5000
  );

  const [deploymentId, setDeploymentId] = useState("");
  const [kind, setKind] = useState<"window" | "startup" | "on_demand" | "manual">("window");
  const [tz, setTz] = useState("UTC");
  const [startHHMM, setStartHHMM] = useState("08:00");
  const [endHHMM, setEndHHMM] = useState("20:00");
  const [missedPolicy, setMissedPolicy] = useState<"skip" | "run_once_if_within_window">("skip");
  const [preemptPolicy, setPreemptPolicy] = useState<"never_preempt" | "drain_lower_priority">("never_preempt");
  const [deleteTarget, setDeleteTarget] = useState<ScheduleItem | null>(null);

  const saveSchedule = async (): Promise<void> => {
    try {
      await api.saveSchedule({
        deployment_id: deploymentId,
        kind,
        timezone: tz,
        missed_event_policy: missedPolicy,
        preemption_policy: preemptPolicy,
        spec: kind === "window" ? { start: startHHMM, end: endHHMM, days: [0, 1, 2, 3, 4, 5, 6] } : {},
      });
      toast.success("Schedule saved");
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const reconcileNow = async (dryRun: boolean): Promise<void> => {
    try {
      const res = await api.reconcileSchedules(dryRun);
      const actions = Array.isArray(res.actions) ? res.actions.length : 0;
      toast.success(
        dryRun
          ? `Dry-run schedule reconciliation evaluated (${actions} action(s) planned)`
          : `Reconciled schedules (${actions} action(s) executed)`
      );
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const columns: Column<ScheduleItem>[] = [
    { key: "deployment_id", label: "Deployment" },
    { key: "kind", label: "Kind" },
    { key: "timezone", label: "IANA Timezone" },
    { key: "missed_event_policy", label: "Missed Event" },
    { key: "preemption_policy", label: "Preemption" },
    {
      key: "enabled",
      label: "Status",
      render: (s) => <Badge label={s.enabled ? "enabled" : "disabled"} variant={s.enabled ? "success" : "neutral"} />,
    },
    {
      key: "actions",
      label: "Actions",
      render: (s) => (
        <Button
          size="sm"
          variant="danger"
          disabled={!mutationsEnabled}
          onClick={() => setDeleteTarget(s)}
        >
          Delete
        </Button>
      ),
    },
  ];

  const inhibited = Boolean(state.data?.resources.sleep_inhibition?.inhibited);

  return (
    <div className="sg-page">
      <PageHeader
        title="Scheduling & Resources"
        status={formatPollStatus(state, inhibited ? "Sleep inhibited by active jobs or imminent schedule window" : "Cooperative per-device planner active")}
      />

      <Panel title="Cooperative Per-Device Resource Leases" count={state.data?.resources.devices.length ?? 0}>
        <div className="sg-stack">
          {(state.data?.resources.devices ?? []).map((dev) => (
            <ResourceMeter
              key={dev.device_id}
              label={`${dev.device_id} · ${dev.vendor} ${dev.arch ?? "unknown"}`}
              totalBytes={dev.total_vram_bytes}
              usedBytes={dev.used_vram_bytes}
              reservedBytes={dev.reserved_vram_bytes ?? 0}
            />
          ))}
        </div>
      </Panel>

      <Panel title="Create Deterministic Schedule">
        <div className="sg-stack">
          <div className="sg-form-grid">
            <Field label="Deployment">
              <select className="sg-select" value={deploymentId} onChange={(e) => setDeploymentId(e.target.value)}>
                <option value="">Select deployment...</option>
                {(state.data?.deployments ?? []).map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.alias} ({d.engine})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Schedule Kind">
              <select
                className="sg-select"
                value={kind}
                onChange={(e) => setKind(e.target.value as "window" | "startup" | "on_demand" | "manual")}
              >
                <option value="window">Time Window</option>
                <option value="startup">On Host Startup</option>
                <option value="on_demand">On Demand (Wake Proxy)</option>
                <option value="manual">Manual</option>
              </select>
            </Field>
            <Field label="IANA Timezone">
              <input className="sg-input" value={tz} onChange={(e) => setTz(e.target.value)} />
            </Field>
            <Field label="Missed-Event Policy">
              <select
                className="sg-select"
                value={missedPolicy}
                onChange={(e) => setMissedPolicy(e.target.value as "skip" | "run_once_if_within_window")}
              >
                <option value="skip">skip</option>
                <option value="run_once_if_within_window">run_once_if_within_window</option>
              </select>
            </Field>
            <Field label="Preemption Policy">
              <select
                className="sg-select"
                value={preemptPolicy}
                onChange={(e) => setPreemptPolicy(e.target.value as "never_preempt" | "drain_lower_priority")}
              >
                <option value="never_preempt">never_preempt (default)</option>
                <option value="drain_lower_priority">drain_lower_priority</option>
              </select>
            </Field>
            {kind === "window" && (
              <>
                <Field label="Window Start (HH:MM)">
                  <input className="sg-input" value={startHHMM} onChange={(e) => setStartHHMM(e.target.value)} />
                </Field>
                <Field label="Window End (HH:MM)">
                  <input className="sg-input" value={endHHMM} onChange={(e) => setEndHHMM(e.target.value)} />
                </Field>
              </>
            )}
          </div>
          <div className="sg-actions">
            <Button variant="primary" disabled={!mutationsEnabled || !deploymentId} onClick={() => void saveSchedule()}>
              Save Schedule
            </Button>
            <Button disabled={!mutationsEnabled} onClick={() => void reconcileNow(true)}>
              Dry-Run Reconcile
            </Button>
            <Button disabled={!mutationsEnabled} onClick={() => void reconcileNow(false)}>
              Reconcile Schedules Now
            </Button>
          </div>
        </div>
      </Panel>

      <Panel title="Configured Schedules" count={state.data?.schedules.length ?? 0}>
        <DataTable
          columns={columns}
          rows={state.data?.schedules ?? []}
          rowKey={(s) => s.id}
          empty={<EmptyState inline message="No schedules configured. Create a startup, on-demand, or time-window schedule above." />}
        />
      </Panel>

      <ConfirmDialog
        visible={deleteTarget !== null}
        title="Delete Schedule"
        message={`Delete ${deleteTarget?.kind ?? ""} schedule for deployment "${deleteTarget?.deployment_id ?? ""}"?`}
        confirmText="Delete"
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => {
          const target = deleteTarget;
          setDeleteTarget(null);
          if (!target) return;
          void api
            .deleteSchedule(target.id)
            .then(() => {
              toast.success("Deleted schedule");
              return state.refresh();
            })
            .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
        }}
      />
    </div>
  );
}
