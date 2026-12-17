import React, { useState } from "react";
import { Badge, Button, DataTable, Disclosure, PageHeader, Panel, useToast } from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api, InventoryDevice } from "../api";
import { ResourceMeter } from "../components/ResourceMeter";
import { usePolledResource } from "../hooks/usePolledResource";

export function HardwarePage(): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(
    async () => {
      const [inv, topo] = await Promise.all([api.inventory(), api.topology()]);
      return { inv, topo };
    },
    10000
  );
  const [hetPlan, setHetPlan] = useState<Record<string, unknown> | null>(null);

  const cols: Column<InventoryDevice>[] = [
    { key: "device_id", label: "PCI BDF", render: (d) => <span className="sg-mono">{d.device_id}</span> },
    { key: "vendor", label: "Vendor" },
    {
      key: "arch",
      label: "Target / Platform",
      render: (d) => <Badge label={d.arch ?? "unknown"} variant={d.arch ? "info" : "neutral"} />,
    },
    {
      key: "numa_node",
      label: "NUMA",
      align: "right",
      render: (d) => (d.numa_node !== null ? String(d.numa_node) : "unknown"),
    },
    {
      key: "total_vram_bytes",
      label: "VRAM",
      align: "right",
      render: (d) =>
        d.total_vram_bytes !== null
          ? `${(d.total_vram_bytes / (1024 ** 3)).toFixed(1)} GiB`
          : "unknown",
    },
  ];

  const devs = state.data?.inv.devices ?? [];
  const amdDevs = devs.filter((d) => d.vendor === "amd");
  const amdArches = Array.from(new Set(amdDevs.filter((d) => d.arch).map((d) => d.arch as string)));
  const isMixedAmd = amdArches.length > 1 || amdArches.includes("gfx906");

  const runHetPlan = async (): Promise<void> => {
    try {
      const res = await api.planHeterogeneousAmd({
        device_pool: amdDevs.map((d) => d.device_id),
        model_id: "qwen4-35b-a3b",
      });
      setHetPlan(res);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="sg-page">
      <PageHeader
        title="Hardware & Topology"
        count={devs.length}
        status="Read-only PCI BDF observations; unavailable counters stay unknown rather than zero."
      />

      {isMixedAmd && (
        <div className="sg-banner warn">
          <strong>Heterogeneous / Vega 20 AMD Pool ({amdArches.join(" + ")}):</strong> Uses isolated{" "}
          <span className="sg-mono">smoothllm-rocm-therock-gfx906</span> under{" "}
          <span className="sg-mono">/opt/smoothllm/therock</span> with Radiance per-rank plugin dispatch (never{" "}
          <span className="sg-mono">HSA_OVERRIDE_GFX_VERSION</span>). Qualification tier remains{" "}
          <span className="sg-mono">experimental</span> until bare-metal MI50 gate passes (ADR-0006).
        </div>
      )}

      <Panel title="Detected Accelerators" count={devs.length}>
        <DataTable columns={cols} rows={devs} rowKey={(d) => d.device_id} />
      </Panel>

      <Panel title="Observed Memory">
        <div className="sg-stack">
          {devs.map((dev) => (
            <ResourceMeter
              key={dev.device_id}
              label={`${dev.device_id} (${dev.vendor} ${dev.arch ?? "unknown"})`}
              totalBytes={dev.total_vram_bytes}
              usedBytes={dev.used_vram_bytes}
            />
          ))}
        </div>
      </Panel>

      {amdDevs.length > 0 && (
        <Panel title="Heterogeneous AMD Planner (ADR-0006)">
          <div className="sg-stack">
            <div className="sg-actions">
              <Button size="sm" onClick={() => void runHetPlan()}>
                Dry-Run Radiance TP + EP Placement
              </Button>
            </div>
            {hetPlan && (
              <Disclosure summary={`Placement plan (${hetPlan.valid ? "valid" : "blocked"})`} defaultOpen>
                <pre className="sg-log-pre">{JSON.stringify(hetPlan, null, 2)}</pre>
              </Disclosure>
            )}
          </div>
        </Panel>
      )}

      <Panel title="PCIe / NUMA / NVMe Topology">
        <Disclosure summary="Raw topology JSON">
          <pre className="sg-log-pre">{JSON.stringify(state.data?.topo ?? {}, null, 2)}</pre>
        </Disclosure>
      </Panel>
    </div>
  );
}
