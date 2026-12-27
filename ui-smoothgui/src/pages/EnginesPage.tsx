import React, { useState } from "react";
import {
  Badge,
  Button,
  ConfirmDialog,
  DataTable,
  EmptyState,
  KeyValue,
  PageHeader,
  Panel,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api, EngineSummary, PackageSnapshotItem } from "../api";
import { formatPollStatus, usePolledResource } from "../hooks/usePolledResource";

function tierVariant(tier: string): "success" | "info" | "warning" | "neutral" {
  if (tier === "physically_qualified") return "success";
  if (tier === "software_verified") return "info";
  if (tier === "package_built") return "warning";
  return "neutral";
}

export function EnginesPage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(() => api.engines(), 15000);
  const [rollbackTarget, setRollbackTarget] = useState<PackageSnapshotItem | null>(null);

  const controlSmoothinfer = async (action: "start" | "restart" | "stop"): Promise<void> => {
    try {
      await api.smoothinferService(action, false);
      toast.success(`smoothinfer.service: ${action} completed (aimee-native-smoothinfer ordered safely)`);
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const installEngine = async (
    engineId: string,
    action: "install" | "upgrade",
    dryRun: boolean
  ): Promise<void> => {
    try {
      const res = await api.installEnginePackages(engineId, [`smoothllm-backend-${engineId}`], dryRun, action);
      toast.success(
        res.dry_run
          ? `Dry-run SmoothAPT ${action} verified for ${engineId}`
          : `Completed SmoothAPT ${action} for ${engineId} (pre-upgrade snapshot recorded)`
      );
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const snapCols: Column<PackageSnapshotItem>[] = [
    { key: "id", label: "Snapshot ID", render: (s) => <span className="sg-mono">{s.id}</span> },
    { key: "engine", label: "Engine" },
    { key: "packages", label: "Packages", render: (s) => <span className="sg-mono">{s.packages.join(", ")}</span> },
    { key: "created_at", label: "Captured (UTC)" },
    {
      key: "actions",
      label: "Rollback",
      render: (s) => (
        <Button
          size="sm"
          variant="danger"
          disabled={!mutationsEnabled}
          onClick={() => setRollbackTarget(s)}
        >
          Rollback
        </Button>
      ),
    },
  ];

  return (
    <div className="sg-page">
      <PageHeader
        title="Engines"
        count={state.data?.engines.length ?? 0}
        status={formatPollStatus(state, "Native Smoothinfer runtime + four-tier qualification honesty: upstream_supported → package_built → software_verified → physically_qualified")}
      />

      {state.data?.smoothinfer && (
        <Panel title="Smoothinfer Native Runtime (Primary Heterogeneous Engine + 3-Slot Aimee Banks)">
          <div className="sg-stack">
            <div className="sg-actions" style={{ justifyContent: "space-between" }}>
              <div className="sg-actions">
                <Badge
                  label={state.data.smoothinfer.installed ? `Installed (${state.data.smoothinfer.version || "detected"})` : "Not installed"}
                  variant={state.data.smoothinfer.installed ? "success" : "warning"}
                />
                <Badge
                  label={`smoothinfer.service: ${state.data.smoothinfer.service.active_state}`}
                  variant={state.data.smoothinfer.service.active ? "success" : "neutral"}
                />
                <Badge
                  label={`aimee-native-smoothinfer: ${state.data.smoothinfer.aimee_native_service.active_state}`}
                  variant={state.data.smoothinfer.aimee_native_service.active ? "info" : "neutral"}
                />
                {state.data.smoothinfer.xdna_kernels_present && (
                  <Badge label="XDNA AIE2 NPU Ready" variant="info" />
                )}
              </div>
              <div className="sg-actions">
                <Button size="sm" disabled={!mutationsEnabled} onClick={() => void controlSmoothinfer("start")}>
                  Start
                </Button>
                <Button size="sm" variant="primary" disabled={!mutationsEnabled} onClick={() => void controlSmoothinfer("restart")}>
                  Restart
                </Button>
                <Button size="sm" variant="danger" disabled={!mutationsEnabled} onClick={() => void controlSmoothinfer("stop")}>
                  Stop
                </Button>
              </div>
            </div>
            <KeyValue label="Backends" value={state.data.smoothinfer.backends.join(", ") || "none"} />
            <KeyValue label="Zero-TCP Unix Socket" value={state.data.smoothinfer.unix_socket} mono />
            <KeyValue label="Active 3-Slot Native Banks" value={String(state.data.smoothinfer.live.native_bank_count)} />
            <KeyValue
              label="Conversation Ingest (:8001 -> Embedded Aimee)"
              value={
                state.data.smoothinfer.live.conversation_ingest?.enabled
                  ? `Enabled over ${state.data.smoothinfer.live.conversation_ingest.aimee_transport ?? "unix"} (${state.data.smoothinfer.live.conversation_ingest.telemetry?.transcripts_ok ?? 0} transcripts / ${state.data.smoothinfer.live.conversation_ingest.telemetry?.memories_ok ?? 0} episodes)`
                  : "Disabled"
              }
            />
            <KeyValue label="Universal Formats" value={state.data.smoothinfer.supported_formats.join(", ")} />
          </div>
        </Panel>
      )}

      {(state.data?.engines ?? []).map((eng: EngineSummary) => {
        const capCols: Column<EngineSummary["capabilities"]["entries"][number]>[] = [
          { key: "backend", label: "Backend" },
          { key: "device_arch", label: "Device Arch" },
          { key: "feature", label: "Feature" },
          {
            key: "qualification_tier",
            label: "Qualification Tier",
            render: (row) => <Badge label={row.qualification_tier} variant={tierVariant(row.qualification_tier)} />,
          },
          { key: "notes", label: "Notes" },
        ];
        return (
          <Panel key={eng.engine_id} title={`${eng.engine_id} (${eng.installation.installed ? "installed" : "not installed"})`}>
            <div className="sg-stack">
              <div className="sg-actions" style={{ justifyContent: "space-between" }}>
                <div className="sg-actions">
                  <Badge
                    label={`Highest tier: ${eng.capabilities.highest_tier}`}
                    variant={tierVariant(eng.capabilities.highest_tier)}
                  />
                  <Badge label={`Aimee Native: ${eng.capabilities.aimee_native_subcommand}`} variant="info" />
                </div>
                <div className="sg-actions">
                  <Button
                    size="sm"
                    disabled={!mutationsEnabled}
                    onClick={() => void installEngine(eng.engine_id, eng.installation.installed ? "upgrade" : "install", true)}
                  >
                    Dry-Run Plan
                  </Button>
                  <Button
                    size="sm"
                    variant="primary"
                    disabled={!mutationsEnabled}
                    onClick={() => void installEngine(eng.engine_id, eng.installation.installed ? "upgrade" : "install", false)}
                  >
                    {eng.installation.installed ? "Upgrade via SmoothAPT" : "Install via SmoothAPT"}
                  </Button>
                </div>
              </div>
              <KeyValue label="Binary" value={eng.installation.binary_path} mono />
              <KeyValue label="Version" value={eng.installation.version || "not detected"} mono />
              <KeyValue label="Detected Backends" value={eng.installation.backends.join(", ") || "none"} />
              <DataTable
                columns={capCols}
                rows={eng.capabilities.entries}
                rowKey={(r, idx) => `${eng.engine_id}-${r.backend}-${r.device_arch}-${r.feature}-${idx}`}
              />
            </div>
          </Panel>
        );
      })}

      <Panel
        title="Reversible Pre-Upgrade Package Snapshots (ADR-0003)"
        count={state.data?.package_snapshots?.length ?? 0}
      >
        <DataTable
          columns={snapCols}
          rows={state.data?.package_snapshots ?? []}
          rowKey={(s) => s.id}
          empty={
            <EmptyState
              inline
              message="No engine package snapshots yet. Upgrading or installing an engine via SmoothAPT records a reversible snapshot here."
            />
          }
        />
      </Panel>

      <ConfirmDialog
        visible={rollbackTarget !== null}
        title="Rollback Engine Package & Config Snapshot"
        message={`Roll back ${rollbackTarget?.engine ?? ""} packages and linked deployment revisions to snapshot ${rollbackTarget?.id ?? ""}?`}
        confirmText="Rollback"
        onCancel={() => setRollbackTarget(null)}
        onConfirm={() => {
          const snap = rollbackTarget;
          setRollbackTarget(null);
          if (!snap) return;
          void api
            .rollbackEnginePackages(snap.engine, {
              snapshot_id: snap.id,
              rollback_deployments: true,
              dry_run: false,
            })
            .then((res) => {
              toast.success(
                res.dry_run
                  ? `Dry-run rollback validated for ${snap.engine}`
                  : `Rolled back ${snap.engine} to snapshot ${snap.id}`
              );
              return state.refresh();
            })
            .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
        }}
      />
    </div>
  );
}
