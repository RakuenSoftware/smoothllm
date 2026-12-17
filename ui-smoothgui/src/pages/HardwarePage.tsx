import React from "react";
import { Badge, DataTable, Disclosure, PageHeader, Panel } from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api, InventoryDevice } from "../api";
import { ResourceMeter } from "../components/ResourceMeter";
import { usePolledResource } from "../hooks/usePolledResource";

export function HardwarePage(): React.JSX.Element {
  const state = usePolledResource(
    async () => {
      const [inv, topo] = await Promise.all([api.inventory(), api.topology()]);
      return { inv, topo };
    },
    10000
  );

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

  return (
    <div className="sg-page">
      <PageHeader
        title="Hardware & Topology"
        count={devs.length}
        status="Read-only PCI BDF observations; unavailable counters stay unknown rather than zero."
      />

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

      <Panel title="PCIe / NUMA / NVMe Topology">
        <Disclosure summary="Raw topology JSON">
          <pre className="sg-log-pre">{JSON.stringify(state.data?.topo ?? {}, null, 2)}</pre>
        </Disclosure>
      </Panel>
    </div>
  );
}
