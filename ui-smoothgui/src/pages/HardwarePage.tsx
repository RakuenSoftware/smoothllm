import React, { useState } from "react";
import { Badge, Button, DataTable, Disclosure, Field, PageHeader, Panel, Switch, useToast } from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api, InventoryDevice } from "../api";
import { ResourceMeter } from "../components/ResourceMeter";
import { formatPollStatus, usePolledResource } from "../hooks/usePolledResource";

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
  const [gateResult, setGateResult] = useState<Record<string, unknown> | null>(null);
  const [hipAbiPassed, setHipAbiPassed] = useState(false);
  const [p2pPassed, setP2pPassed] = useState(false);
  const [det3xPassed, setDet3xPassed] = useState(false);
  const [longCtxPassed, setLongCtxPassed] = useState(false);
  const [soakZeroHangs, setSoakZeroHangs] = useState(false);
  const [overheadGib, setOverheadGib] = useState(1.0);
  const [soakHours, setSoakHours] = useState(0);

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

  const runMi50Gate = async (): Promise<void> => {
    try {
      const res = await api.evaluateHeterogeneousAmdGate({
        same_process_hip_abi_passed: hipAbiPassed,
        p2p_dma_matrix_passed: p2pPassed,
        determinism_3x_passed: det3xPassed,
        max_overhead_gib_per_gpu: overheadGib,
        six_x_512k_q8_passed: longCtxPassed,
        soak_hours: soakHours,
        soak_zero_hangs: soakZeroHangs,
      });
      setGateResult(res);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="sg-page">
      <PageHeader
        title="Hardware & Topology"
        count={devs.length}
        status={formatPollStatus(state, "Read-only PCI BDF observations; unavailable counters stay unknown rather than zero.")}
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
        <Panel title="Heterogeneous AMD Planner & MI50 Expansion Gate (ADR-0006)">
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
            <Disclosure summary="Evaluate MI50 Expansion Go/No-Go Gate (2× XTX + 1× MI50)">
              <div className="sg-stack">
                <div className="sg-form-grid">
                  <Switch checked={hipAbiPassed} label="Same-process gfx1100 + gfx906 HIP ABI passed" onChange={setHipAbiPassed} />
                  <Switch checked={p2pPassed} label="Bidirectional P2P/DMA matrix passed" onChange={setP2pPassed} />
                  <Switch checked={det3xPassed} label="3-repeat greedy determinism passed" onChange={setDet3xPassed} />
                  <Switch checked={longCtxPassed} label="6 × 512K Q8 KV long-context passed" onChange={setLongCtxPassed} />
                  <Switch checked={soakZeroHangs} label="24h soak completed with zero AMDKFD hangs" onChange={setSoakZeroHangs} />
                  <Field label="Measured Overhead (GiB/GPU, target <= 1.0)">
                    <input
                      className="sg-input"
                      type="number"
                      step="0.05"
                      value={overheadGib}
                      onChange={(e) => setOverheadGib(Number(e.target.value) || 0)}
                    />
                  </Field>
                  <Field label="Soak Duration (hours, target >= 24)">
                    <input
                      className="sg-input"
                      type="number"
                      step="1"
                      value={soakHours}
                      onChange={(e) => setSoakHours(Number(e.target.value) || 0)}
                    />
                  </Field>
                </div>
                <div className="sg-actions">
                  <Button size="sm" variant="primary" onClick={() => void runMi50Gate()}>
                    Evaluate MI50 Go/No-Go Gate
                  </Button>
                </div>
                {gateResult && (
                  <div className={`sg-banner ${gateResult.approved_for_additional_mi50 ? "" : "warn"}`}>
                    Gate verdict:{" "}
                    <strong>
                      {gateResult.approved_for_additional_mi50
                        ? "APPROVED for additional MI50 (physically_qualified)"
                        : "HOLD — physical qualification criteria incomplete (software_verified)"}
                    </strong>
                  </div>
                )}
              </div>
            </Disclosure>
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
