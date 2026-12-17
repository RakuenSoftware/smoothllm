import React from "react";
import { Badge, Button, DataTable, KeyValue, PageHeader, Panel, useToast } from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api, EngineSummary } from "../api";
import { usePolledResource } from "../hooks/usePolledResource";

function tierVariant(tier: string): "success" | "info" | "warning" | "neutral" {
  if (tier === "physically_qualified") return "success";
  if (tier === "software_verified") return "info";
  if (tier === "package_built") return "warning";
  return "neutral";
}

export function EnginesPage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(() => api.engines(), 15000);

  const installEngine = async (engineId: string): Promise<void> => {
    try {
      const res = await api.installEnginePackages(engineId, [`smoothllm-backend-${engineId}`], false);
      toast.success(res.dry_run ? `Dry-run package check passed for ${engineId}` : `Installed ${engineId}`);
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="sg-page">
      <PageHeader
        title="Engines"
        count={state.data?.engines.length ?? 0}
        status="Four-tier qualification honesty: upstream_supported → package_built → software_verified → physically_qualified"
      />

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
                <Button
                  size="sm"
                  variant="primary"
                  disabled={!mutationsEnabled}
                  onClick={() => void installEngine(eng.engine_id)}
                >
                  {eng.installation.installed ? "Upgrade via SmoothAPT" : "Install via SmoothAPT"}
                </Button>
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
    </div>
  );
}
