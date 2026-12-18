import React, { useEffect, useState } from "react";
import {
  Badge,
  Button,
  ConfirmDialog,
  DataTable,
  Disclosure,
  EmptyState,
  ErrorBoundary,
  Field,
  KeyValue,
  PageHeader,
  Panel,
  Switch,
  Tabs,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import {
  api,
  GateOrVerifyResponse,
  InventoryDevice,
  NetworkInterfaceInfo,
  ProfileSummary,
  TupleSummary,
} from "../api";
import { LogViewer } from "../components/LogViewer";
import { formatPollStatus, usePolledResource } from "../hooks/usePolledResource";

export function NetworkPage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(() => api.network(), 10000);

  // Dirty-form preservation: background refreshes never overwrite user edits
  const [dirty, setDirty] = useState(false);
  const [iface, setIface] = useState("");
  const [mode, setMode] = useState<"dhcp" | "static">("dhcp");
  const [address, setAddress] = useState("");
  const [gateway, setGateway] = useState("");
  const [dns, setDns] = useState("");
  const [confirmOpen, setConfirmOpen] = useState(false);

  useEffect(() => {
    if (!dirty && state.data?.interfaces.length && !iface) {
      const first = state.data.interfaces[0];
      setIface(first.interface);
      setMode(first.mode);
    }
  }, [dirty, iface, state.data]);

  const cols: Column<NetworkInterfaceInfo>[] = [
    { key: "interface", label: "Interface", render: (r) => <span className="sg-mono">{r.interface}</span> },
    { key: "operstate", label: "State" },
    { key: "mode", label: "Mode" },
    { key: "mac", label: "MAC", render: (r) => <span className="sg-mono">{r.mac}</span> },
    {
      key: "addresses",
      label: "IPv4",
      render: (r) => r.addresses.map((a) => `${a.local}/${a.prefixlen}`).join(", ") || "—",
    },
  ];

  return (
    <div className="sg-page">
      <PageHeader title="Network" count={state.data?.interfaces.length ?? 0} status={formatPollStatus(state)} />

      <Panel title="Interfaces">
        <DataTable columns={cols} rows={state.data?.interfaces ?? []} rowKey={(r) => r.interface} />
      </Panel>

      <Panel title="Configure systemd-networkd Interface">
        <div className="sg-stack">
          <div className="sg-form-grid">
            <Field label="Interface">
              <input
                className="sg-input"
                value={iface}
                onChange={(e) => {
                  setDirty(true);
                  setIface(e.target.value);
                }}
              />
            </Field>
            <Field label="Mode">
              <select
                className="sg-select"
                value={mode}
                onChange={(e) => {
                  setDirty(true);
                  setMode(e.target.value as "dhcp" | "static");
                }}
              >
                <option value="dhcp">DHCP</option>
                <option value="static">Static IPv4</option>
              </select>
            </Field>
            {mode === "static" && (
              <>
                <Field label="IPv4 CIDR">
                  <input
                    className="sg-input"
                    placeholder="192.0.2.10/24"
                    value={address}
                    onChange={(e) => {
                      setDirty(true);
                      setAddress(e.target.value);
                    }}
                  />
                </Field>
                <Field label="Gateway">
                  <input
                    className="sg-input"
                    placeholder="192.0.2.1"
                    value={gateway}
                    onChange={(e) => {
                      setDirty(true);
                      setGateway(e.target.value);
                    }}
                  />
                </Field>
                <Field label="DNS (comma-separated)">
                  <input
                    className="sg-input"
                    placeholder="192.0.2.1"
                    value={dns}
                    onChange={(e) => {
                      setDirty(true);
                      setDns(e.target.value);
                    }}
                  />
                </Field>
              </>
            )}
          </div>
          <div className="sg-actions">
            <Button
              variant="primary"
              disabled={!mutationsEnabled || !iface.trim()}
              onClick={() => setConfirmOpen(true)}
            >
              Apply Network Config
            </Button>
          </div>
        </div>
      </Panel>

      <ConfirmDialog
        visible={confirmOpen}
        title="Apply Network Configuration"
        message={`Write systemd-networkd configuration for "${iface}" (${mode})? Changing an active management interface may interrupt your session.`}
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => {
          setConfirmOpen(false);
          void api
            .configureNetwork({
              interface: iface,
              mode,
              ...(mode === "static"
                ? {
                    address,
                    gateway: gateway || undefined,
                    dns: dns ? dns.split(",").map((s) => s.trim()).filter(Boolean) : undefined,
                  }
                : {}),
            })
            .then(() => {
              setDirty(false);
              toast.success(`Configured ${iface}`);
              return state.refresh();
            })
            .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
        }}
      />
    </div>
  );
}

interface AmdDpmRow {
  card: string;
  dpm_level: string;
  active_profile: string;
}

interface GpuPowerCapRow {
  device_id: string;
  card: string | null;
  vendor: string;
  arch: string | null;
  supported: boolean;
  control_method: string;
  current_draw_w: number | null;
  current_cap_w: number | null;
  default_cap_w: number | null;
  min_cap_w: number | null;
  max_cap_w: number | null;
}

export function PowerPage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(
    async () => {
      const [power, inv] = await Promise.all([api.powerStatus(), api.inventory()]);
      return { power, inv };
    },
    8000
  );

  const [dirty, setDirty] = useState(false);
  const [idleMinutes, setIdleMinutes] = useState(15);
  const [ignoreVram, setIgnoreVram] = useState(false);
  const [confirmHighDpm, setConfirmHighDpm] = useState(false);
  const [capInputs, setCapInputs] = useState<Record<string, string>>({});
  const [persistCaps, setPersistCaps] = useState(true);

  useEffect(() => {
    const cfg = state.data?.power.config as Record<string, unknown> | undefined;
    if (!dirty && cfg) {
      setIdleMinutes(Math.max(1, Math.round(Number(cfg.idle_timeout_s ?? 900) / 60)));
      setIgnoreVram(Boolean(cfg.ignore_vram_residency));
    }
  }, [dirty, state.data]);

  const sleepDaemon = state.data?.power.sleep_daemon as { active?: boolean; enabled?: boolean } | undefined;
  const inhibition = state.data?.power.sleep_inhibition as { inhibited?: boolean; reasons?: string[] } | undefined;
  const rawDpm = state.data?.power.amd_dpm_state as Record<string, { dpm_level?: string | null; active_profile?: string | null }> | undefined;
  const gpuCapRows = (state.data?.power.gpu_power_caps as GpuPowerCapRow[] | undefined) ?? [];
  const dpmRows: AmdDpmRow[] = Object.entries(rawDpm ?? {}).map(([card, info]) => ({
    card,
    dpm_level: info?.dpm_level ?? "unknown",
    active_profile: info?.active_profile ?? "default",
  }));

  const dpmCols: Column<AmdDpmRow>[] = [
    { key: "card", label: "DRM Card", render: (r) => <span className="sg-mono">{r.card}</span> },
    { key: "dpm_level", label: "DPM Level", render: (r) => <Badge label={r.dpm_level} variant={r.dpm_level === "high" ? "warning" : "info"} /> },
    { key: "active_profile", label: "Power Profile" },
  ];

  const capCols: Column<GpuPowerCapRow>[] = [
    {
      key: "device_id",
      label: "GPU (PCI BDF)",
      render: (r) => (
        <span className="sg-mono">
          {r.device_id}
          {r.card ? ` (${r.card})` : ""}
        </span>
      ),
    },
    {
      key: "arch",
      label: "Vendor / Target",
      render: (r) => <span className="sg-mono">{`${r.vendor}/${r.arch ?? "unknown"}`}</span>,
    },
    {
      key: "current_draw_w",
      label: "Draw / Cap (W)",
      align: "right",
      render: (r) => {
        const draw = r.current_draw_w != null ? `${r.current_draw_w.toFixed(1)}W` : "—";
        const cap = r.current_cap_w != null ? `${r.current_cap_w.toFixed(0)}W` : "—";
        return `${draw} / ${cap}`;
      },
    },
    {
      key: "range",
      label: "Range / Default (W)",
      align: "right",
      render: (r) => {
        const lo = r.min_cap_w != null ? `${r.min_cap_w.toFixed(0)}` : "?";
        const hi = r.max_cap_w != null ? `${r.max_cap_w.toFixed(0)}` : "?";
        const def = r.default_cap_w != null ? ` (def ${r.default_cap_w.toFixed(0)}W)` : "";
        return r.supported ? `${lo}–${hi}W${def}` : "read-only";
      },
    },
    {
      key: "set_cap",
      label: "Target Cap (W)",
      render: (r) =>
        r.supported ? (
          <div className="sg-actions">
            <input
              className="sg-input"
              style={{ width: 92 }}
              type="number"
              min={r.min_cap_w ?? 1}
              max={r.max_cap_w ?? undefined}
              placeholder={r.current_cap_w != null ? String(Math.round(r.current_cap_w)) : "W"}
              value={capInputs[r.device_id] ?? ""}
              onChange={(e) =>
                setCapInputs((prev) => ({
                  ...prev,
                  [r.device_id]: e.target.value,
                }))
              }
            />
            <Button
              size="sm"
              variant="primary"
              disabled={!mutationsEnabled || !capInputs[r.device_id]}
              onClick={() => {
                const watts = Number(capInputs[r.device_id]);
                if (!Number.isFinite(watts) || watts <= 0) {
                  toast.error("Enter a positive wattage");
                  return;
                }
                void api
                  .setGpuPowerCaps({ [r.device_id]: watts }, { persist: persistCaps })
                  .then(() => {
                    toast.success(`Set ${r.device_id} power cap to ${watts}W`);
                    return state.refresh();
                  })
                  .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
              }}
            >
              Apply
            </Button>
          </div>
        ) : (
          <Badge label={r.control_method || "unsupported"} variant="neutral" />
        ),
    },
  ];

  const gpuCols: Column<InventoryDevice>[] = [
    { key: "device_id", label: "PCI BDF", render: (d) => <span className="sg-mono">{d.device_id}</span> },
    { key: "vendor", label: "Vendor" },
    { key: "arch", label: "Target", render: (d) => <span className="sg-mono">{d.arch ?? "unknown"}</span> },
    {
      key: "used_vram_bytes",
      label: "VRAM Used / Total",
      align: "right",
      render: (d) =>
        d.total_vram_bytes !== null && d.used_vram_bytes !== null
          ? `${(d.used_vram_bytes / (1024 ** 3)).toFixed(1)} / ${(d.total_vram_bytes / (1024 ** 3)).toFixed(1)} GiB`
          : "unknown",
    },
  ];

  return (
    <div className="sg-page">
      <PageHeader title="Power, WoL & GPU DPM" status={formatPollStatus(state)} />

      {inhibition?.inhibited && (
        <div className="sg-banner warn">
          Sleep inhibited: {(inhibition.reasons ?? []).join("; ")}
        </div>
      )}

      <Panel title="Wake-on-LAN & AMD GPU DPM Policy">
        <div className="sg-stack">
          <div className="sg-actions">
            <Button
              disabled={!mutationsEnabled}
              onClick={() =>
                void api
                  .enableWol()
                  .then(() => toast.success("Armed Wake-on-LAN"))
                  .catch((err) => toast.error(err instanceof Error ? err.message : String(err)))
              }
            >
              Arm WoL
            </Button>
            <Button
              disabled={!mutationsEnabled}
              onClick={() =>
                void api
                  .setAmdDpmPolicy("compute_auto")
                  .then(() => {
                    toast.success("Applied compute_auto DPM policy");
                    return state.refresh();
                  })
                  .catch((err) => toast.error(err instanceof Error ? err.message : String(err)))
              }
            >
              DPM: compute_auto
            </Button>
            <Button disabled={!mutationsEnabled} onClick={() => setConfirmHighDpm(true)}>
              DPM: layer_split_high (opt-in)
            </Button>
            <Button
              disabled={!mutationsEnabled}
              onClick={() =>
                void api
                  .setAmdDpmPolicy("restore")
                  .then(() => {
                    toast.success("Restored AMD DPM state");
                    return state.refresh();
                  })
                  .catch((err) => toast.error(err instanceof Error ? err.message : String(err)))
              }
            >
              Restore DPM
            </Button>
          </div>
          {dpmRows.length > 0 && (
            <DataTable columns={dpmCols} rows={dpmRows} rowKey={(r) => r.card} />
          )}
        </div>
      </Panel>

      <Panel title="GPU Wattage Caps (Power Limits)" count={gpuCapRows.length}>
        <div className="sg-stack">
          <div className="sg-actions">
            <Switch
              checked={persistCaps}
              disabled={!mutationsEnabled}
              label="Persist caps in power.json (re-apply after S3 resume)"
              onChange={(v) => setPersistCaps(v)}
            />
            <Button
              disabled={!mutationsEnabled || gpuCapRows.every((g) => !g.supported)}
              onClick={() =>
                void api
                  .restoreGpuPowerCaps({ use_hardware_default: true, persist: persistCaps })
                  .then(() => {
                    toast.success("Restored hardware default GPU power caps");
                    return state.refresh();
                  })
                  .catch((err) => toast.error(err instanceof Error ? err.message : String(err)))
              }
            >
              Restore Defaults
            </Button>
          </div>
          <DataTable
            columns={capCols}
            rows={gpuCapRows}
            rowKey={(r) => r.device_id}
            empty={<EmptyState inline message="No GPUs with wattage-cap telemetry detected." />}
          />
        </div>
      </Panel>

      <Panel title="Per-GPU PCI BDF Telemetry" count={state.data?.inv.devices.length ?? 0}>
        <DataTable
          columns={gpuCols}
          rows={state.data?.inv.devices ?? []}
          rowKey={(d) => d.device_id}
          empty={<EmptyState inline message="No GPU accelerators detected in PCI inventory." />}
        />
      </Panel>

      <Panel title="Idle Auto-Sleep (smoothllm-sleepd)">
        <div className="sg-stack">
          <Switch
            checked={Boolean(sleepDaemon?.enabled)}
            disabled={!mutationsEnabled}
            label="Enable smoothllm-sleepd auto-sleep daemon"
            onChange={(checked) =>
              void api
                .setSleepDaemon(checked)
                .then(() => {
                  toast.success(checked ? "Enabled smoothllm-sleepd" : "Disabled smoothllm-sleepd");
                  return state.refresh();
                })
                .catch((err) => toast.error(err instanceof Error ? err.message : String(err)))
            }
          />
          <div className="sg-form-grid">
            <Field label="Idle Timeout (minutes)">
              <input
                className="sg-input"
                type="number"
                min={1}
                value={idleMinutes}
                onChange={(e) => {
                  setDirty(true);
                  setIdleMinutes(Number(e.target.value) || 15);
                }}
              />
            </Field>
            <Field label="Resident Model Policy">
              <Switch
                checked={ignoreVram}
                label="Ignore idle VRAM residency"
                onChange={(v) => {
                  setDirty(true);
                  setIgnoreVram(v);
                }}
              />
            </Field>
          </div>
          <div className="sg-actions">
            <Button
              variant="primary"
              disabled={!mutationsEnabled}
              onClick={() =>
                void api
                  .updatePowerConfig({
                    idle_timeout_s: idleMinutes * 60,
                    ignore_vram_residency: ignoreVram,
                  })
                  .then(() => {
                    setDirty(false);
                    toast.success("Saved power configuration");
                    return state.refresh();
                  })
                  .catch((err) => toast.error(err instanceof Error ? err.message : String(err)))
              }
            >
              Save Power Policy
            </Button>
          </div>
        </div>
      </Panel>

      <ConfirmDialog
        visible={confirmHighDpm}
        title="Enable layer_split_high DPM Policy"
        message="Lock AMD GPUs to COMPUTE + high DPM clocks? Idle power draw will increase until restored."
        onCancel={() => setConfirmHighDpm(false)}
        onConfirm={() => {
          setConfirmHighDpm(false);
          void api
            .setAmdDpmPolicy("layer_split_high")
            .then(() => {
              toast.success("Applied layer_split_high DPM policy");
              return state.refresh();
            })
            .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
        }}
      />
    </div>
  );
}

export function TuplesPage(): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(
    async () => {
      const [tuples, rec] = await Promise.all([api.tuples(), api.recommendTuples()]);
      return { tuples: tuples.tuples, recommended: (rec.recommended_tuples as string[] | undefined) ?? [] };
    },
    30000
  );
  const [result, setResult] = useState<GateOrVerifyResponse | null>(null);
  const recommendedSet = new Set(state.data?.recommended ?? []);

  const cols: Column<TupleSummary>[] = [
    {
      key: "tuple_id",
      label: "Tuple ID",
      render: (t) => (
        <div className="sg-actions">
          <span className="sg-mono">{t.tuple_id}</span>
          {recommendedSet.has(t.tuple_id) && <Badge label="recommended" variant="success" />}
        </div>
      ),
    },
    { key: "milestone", label: "Milestone" },
    {
      key: "tier",
      label: "Tier",
      render: (t) => (
        <Badge
          label={t.tier}
          variant={t.tier === "qualified" ? "success" : t.tier === "candidate" ? "info" : "warning"}
        />
      ),
    },
    { key: "checked_date", label: "Checked" },
    {
      key: "actions",
      label: "Actions",
      render: (t) => (
        <div className="sg-actions">
          <Button
            size="sm"
            onClick={() =>
              void api
                .verifyTuple(t.tuple_id)
                .then(setResult)
                .catch((err) => toast.error(err instanceof Error ? err.message : String(err)))
            }
          >
            Verify
          </Button>
          <Button
            size="sm"
            variant="primary"
            onClick={() =>
              void api
                .gateTuple(t.tuple_id)
                .then(setResult)
                .catch((err) => toast.error(err instanceof Error ? err.message : String(err)))
            }
          >
            Run Gate
          </Button>
        </div>
      ),
    },
  ];

  return (
    <div className="sg-page">
      <PageHeader title="Tuples & Qualification Gate" count={state.data?.tuples.length ?? 0} status={formatPollStatus(state)} />

      <Panel title="Packaged Runtime Tuples">
        <DataTable columns={cols} rows={state.data?.tuples ?? []} rowKey={(t) => t.tuple_id} />
      </Panel>

      {result && (
        <Panel title={`Result: ${result.tuple_id} (${result.passed ? "PASSED" : "FAILED"})`}>
          <div className="sg-stack">
            <KeyValue
              label="Summary"
              value={`PASS: ${result.summary.pass} · WARN: ${result.summary.warn} · FAIL: ${result.summary.fail}`}
            />
            {result.checks.map((c) => (
              <div key={c.name} className="sg-actions" style={{ justifyContent: "space-between" }}>
                <span className="sg-mono">{c.name}</span>
                <span>{c.detail}</span>
                <Badge
                  label={c.status.toUpperCase()}
                  variant={c.status === "pass" ? "success" : c.status === "warn" ? "warning" : "error"}
                />
              </div>
            ))}
            <Disclosure summary="Raw verification JSON">
              <pre className="sg-log-pre">{JSON.stringify(result, null, 2)}</pre>
            </Disclosure>
          </div>
        </Panel>
      )}
    </div>
  );
}

export function ProfilesPage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(() => api.profiles(), 15000);
  const [confirmProfile, setConfirmProfile] = useState<string | null>(null);

  const cols: Column<ProfileSummary>[] = [
    { key: "name", label: "Profile" },
    { key: "summary", label: "Summary" },
    {
      key: "active",
      label: "State",
      render: (p) =>
        p.name === state.data?.active_profile ? (
          <Badge label="active" variant="success" />
        ) : (
          <Badge label="available" variant="neutral" />
        ),
    },
    {
      key: "actions",
      label: "Actions",
      render: (p) => (
        <Button
          size="sm"
          variant="primary"
          disabled={!mutationsEnabled || p.name === state.data?.active_profile}
          onClick={() => setConfirmProfile(p.name)}
        >
          Activate
        </Button>
      ),
    },
  ];

  return (
    <div className="sg-page">
      <PageHeader title="TuneD Profiles" count={state.data?.profiles.length ?? 0} status={formatPollStatus(state)} />

      <Panel title="Packaged Profiles">
        <DataTable columns={cols} rows={state.data?.profiles ?? []} rowKey={(p) => p.name} />
      </Panel>

      <ConfirmDialog
        visible={confirmProfile !== null}
        title="Switch TuneD Profile"
        message={`Activate TuneD profile "${confirmProfile ?? ""}"?`}
        onCancel={() => setConfirmProfile(null)}
        onConfirm={() => {
          const name = confirmProfile;
          setConfirmProfile(null);
          if (!name) return;
          void api
            .selectProfile(name)
            .then(() => {
              toast.success(`Activated ${name}`);
              return state.refresh();
            })
            .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
        }}
      />
    </div>
  );
}

export function DiagnosticsPage(): React.JSX.Element {
  const toast = useToast();
  const [tab, setTab] = useState("rollback");
  const [exporting, setExporting] = useState(false);

  const state = usePolledResource(
    async () => {
      const [diagRes, aptRes, rollbackRes, rollbackPlanRes, auditRes] = await Promise.allSettled([
        api.diagnostics(),
        api.aptStatus(),
        api.rollback(),
        api.rollbackPlan(),
        api.auditEvents(),
      ]);
      const errors: Record<string, string> = {};
      if (diagRes.status === "rejected") errors.diag = String(diagRes.reason);
      if (aptRes.status === "rejected") errors.apt = String(aptRes.reason);
      if (rollbackRes.status === "rejected") errors.rollback = String(rollbackRes.reason);
      if (rollbackPlanRes.status === "rejected") errors.rollbackPlan = String(rollbackPlanRes.reason);
      if (auditRes.status === "rejected") errors.audit = String(auditRes.reason);
      return {
        diag: diagRes.status === "fulfilled" ? diagRes.value : null,
        apt: aptRes.status === "fulfilled" ? aptRes.value : null,
        rollback: rollbackRes.status === "fulfilled" ? rollbackRes.value : null,
        rollbackPlan: rollbackPlanRes.status === "fulfilled" ? rollbackPlanRes.value : null,
        audit: auditRes.status === "fulfilled" ? auditRes.value.events : [],
        errors,
      };
    },
    15000
  );

  const exportRedactedBundle = async (): Promise<void> => {
    setExporting(true);
    try {
      const bundle = await api.diagnosticsExport();
      const jsonText = JSON.stringify(bundle, null, 2) + "\n";
      const blob = new Blob([jsonText], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "smoothllm-diagnostics-redacted.json";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      toast.success("Downloaded secret- and prompt-redacted diagnostics bundle");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    } finally {
      setExporting(false);
    }
  };

  const errs = state.data?.errors ?? {};

  return (
    <div className="sg-page">
      <PageHeader
        title="Diagnostics & Recovery"
        status={formatPollStatus(state, "Secrets and prompts are redacted on export")}
        actions={
          <Button size="sm" disabled={exporting} onClick={() => void exportRedactedBundle()}>
            {exporting ? "Exporting..." : "Export Redacted Diagnostics"}
          </Button>
        }
      />

      <Tabs
        ariaLabel="Diagnostics sections"
        value={tab}
        onChange={setTab}
        options={[
          { value: "rollback", label: "APT & LKG Rollback" },
          { value: "audit", label: "Audit Trail" },
          { value: "raw", label: "Raw Diagnostics" },
        ]}
      />

      {tab === "rollback" && (
        <ErrorBoundary
          label="DiagnosticsRollbackPanel"
          fallback={<div className="sg-banner error">Rollback panel failed to render; switch tabs to inspect audit or diagnostics.</div>}
        >
          <Panel title="APT Pinning & LKG Rollback Plan">
            <div className="sg-stack">
              {(errs.apt || errs.rollback || errs.rollbackPlan) && (
                <div className="sg-banner warn">
                  Partial API failure isolated: {[errs.apt, errs.rollback, errs.rollbackPlan].filter(Boolean).join(" | ")}
                </div>
              )}
              <KeyValue label="APT Policy Healthy" value={String(state.data?.apt?.healthy ?? "unknown")} />
              <KeyValue label="Current Kernel" value={String(state.data?.rollback?.current_kernel ?? "unknown")} mono />
              <Disclosure summary="Last-Known-Good (LKG) Rollback Plan" defaultOpen>
                <pre className="sg-log-pre">{JSON.stringify(state.data?.rollbackPlan ?? {}, null, 2)}</pre>
              </Disclosure>
              <Disclosure summary="APT Pinning & Channel Inspection">
                <pre className="sg-log-pre">{JSON.stringify(state.data?.apt ?? {}, null, 2)}</pre>
              </Disclosure>
            </div>
          </Panel>
        </ErrorBoundary>
      )}

      {tab === "audit" && (
        <ErrorBoundary
          label="DiagnosticsAuditPanel"
          fallback={<div className="sg-banner error">Audit panel failed to render; rollback and raw diagnostics remain available.</div>}
        >
          <Panel title="Audit Trail (Append-Only)" count={state.data?.audit.length ?? 0}>
            {errs.audit && <div className="sg-banner warn">Audit endpoint error: {errs.audit}</div>}
            <LogViewer
              title="Recent Mutation Audit Events"
              redacted
              logs={(state.data?.audit ?? [])
                .map((e) => `[${String(e.timestamp)}] ${String(e.actor)} ${String(e.action)} target=${String(e.target_id)} outcome=${String(e.outcome)}`)
                .join("\n")}
              onRefresh={() => void state.refresh()}
            />
          </Panel>
        </ErrorBoundary>
      )}

      {tab === "raw" && (
        <ErrorBoundary
          label="DiagnosticsRawPanel"
          fallback={<div className="sg-banner error">Raw diagnostics panel failed to render.</div>}
        >
          <Panel title="Raw System Diagnostics">
            {errs.diag && <div className="sg-banner warn">Diagnostics endpoint error: {errs.diag}</div>}
            <Disclosure summary="Inspect redacted host JSON" defaultOpen>
              <pre className="sg-log-pre">{JSON.stringify(state.data?.diag ?? {}, null, 2)}</pre>
            </Disclosure>
          </Panel>
        </ErrorBoundary>
      )}
    </div>
  );
}
