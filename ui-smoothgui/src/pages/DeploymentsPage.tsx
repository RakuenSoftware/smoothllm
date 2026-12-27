import React, { useMemo, useState } from "react";
import {
  Badge,
  Button,
  ConfirmDialog,
  DataTable,
  DiffViewer,
  Disclosure,
  EmptyState,
  Field,
  PageHeader,
  Panel,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { AimeeNativePolicyInput, api, DeploymentItem } from "../api";
import { AimeeNativeCheckbox } from "../components/AimeeNativeCheckbox";
import { LogViewer } from "../components/LogViewer";
import { formatPollStatus, usePolledResource } from "../hooks/usePolledResource";

const DEFAULT_AIMEE_POLICY: AimeeNativePolicyInput = {
  enabled: true,
  store: "all",
  limit_tokens: 6144,
  native_tools: true,
  native_budget_tokens: 16384,
  warm_on_cold: true,
  ingest_conversations: true,
};

export function DeploymentsPage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(
    async () => {
      const [deps, models, inv, engines] = await Promise.all([
        api.deployments(),
        api.models(),
        api.inventory(),
        api.engines(),
      ]);
      return { deps: deps.deployments, models: models.models, inv, legacyRadiance: engines.legacy_radiance };
    },
    5000
  );

  // Local deployment draft (isolated from polling so edits are never overwritten)
  const [editingId, setEditingId] = useState<string | null>(null);
  const [alias, setAlias] = useState("primary");
  const [engine, setEngine] = useState<"smoothinfer" | "llamacpp" | "radiance">("smoothinfer");
  const [modelId, setModelId] = useState("");
  const [selectedDevices, setSelectedDevices] = useState<string[]>([]);
  const [maxTokens, setMaxTokens] = useState(8192);
  const [maxSeqs, setMaxSeqs] = useState(2);
  const [kvDtype, setKvDtype] = useState("q8_0");
  const [listenPort, setListenPort] = useState(8000);
  const [priority, setPriority] = useState(50);
  const [startupPolicy, setStartupPolicy] = useState("manual");
  const [wakePolicy, setWakePolicy] = useState("restore_on_wake");
  const [mutexGroup, setMutexGroup] = useState("");
  const [aimeePolicy, setAimeePolicy] = useState<AimeeNativePolicyInput>(DEFAULT_AIMEE_POLICY);
  const [preview, setPreview] = useState<Record<string, unknown> | null>(null);
  const [logsView, setLogsView] = useState<{ dep: DeploymentItem; text: string } | null>(null);
  const [confirmAction, setConfirmAction] = useState<{
    kind: "drain" | "restart" | "rollback" | "delete";
    dep: DeploymentItem;
  } | null>(null);

  const selectedModel = useMemo(
    () => (state.data?.models ?? []).find((m) => m.id === modelId) ?? null,
    [state.data?.models, modelId]
  );

  const handleModelSelect = (nextId: string): void => {
    setModelId(nextId);
    const mdl = (state.data?.models ?? []).find((m) => m.id === nextId);
    const savedPref = mdl?.metadata?.aimee_native_default_policy as AimeeNativePolicyInput | undefined;
    if (savedPref && typeof savedPref === "object" && typeof savedPref.enabled === "boolean") {
      setAimeePolicy({ ...DEFAULT_AIMEE_POLICY, ...savedPref });
    } else {
      setAimeePolicy(DEFAULT_AIMEE_POLICY);
    }
  };

  const loadForEdit = (dep: DeploymentItem): void => {
    const cfg = dep.config ?? {};
    const anCfg = cfg.aimee_native as AimeeNativePolicyInput | undefined;
    setEditingId(dep.id);
    setAlias(dep.alias);
    setEngine(dep.engine === "llamacpp" ? "llamacpp" : dep.engine === "radiance" ? "radiance" : "smoothinfer");
    setModelId(dep.model_id);
    setSelectedDevices([...dep.device_pool]);
    setMaxTokens(Number(cfg.max_tokens_per_seq ?? 8192));
    setMaxSeqs(Number(cfg.max_num_seqs ?? 2));
    setKvDtype(String(cfg.kv_cache_dtype ?? "q8_0"));
    setListenPort(Number(cfg.listen_port ?? 8000));
    setPriority(Number(dep.priority ?? 50));
    setStartupPolicy(dep.startup_policy || "manual");
    setWakePolicy(dep.wake_policy || "restore_on_wake");
    setMutexGroup(dep.mutex_group || String(cfg.mutex_group ?? ""));
    setAimeePolicy(anCfg ? { ...DEFAULT_AIMEE_POLICY, ...anCfg } : DEFAULT_AIMEE_POLICY);
    setPreview(null);
  };

  const resetDraft = (): void => {
    setEditingId(null);
    setAlias("primary");
    setEngine("smoothinfer");
    setModelId("");
    setSelectedDevices([]);
    setMaxTokens(8192);
    setMaxSeqs(2);
    setKvDtype("q8_0");
    setListenPort(8000);
    setPriority(50);
    setStartupPolicy("manual");
    setWakePolicy("restore_on_wake");
    setMutexGroup("");
    setAimeePolicy(DEFAULT_AIMEE_POLICY);
    setPreview(null);
  };

  const toggleDevice = (bdf: string): void => {
    setSelectedDevices((prev) => (prev.includes(bdf) ? prev.filter((x) => x !== bdf) : [...prev, bdf]));
  };

  const applyPreset = (preset: "balanced" | "quality" | "speed" | "context" | "concurrency"): void => {
    if (preset === "quality") {
      setKvDtype("q8_0");
      setMaxTokens(32768);
      setMaxSeqs(2);
    } else if (preset === "speed") {
      setKvDtype("f16");
      setMaxTokens(8192);
      setMaxSeqs(1);
    } else if (preset === "context") {
      setKvDtype("q8_0");
      setMaxTokens(131072);
      setMaxSeqs(2);
    } else if (preset === "concurrency") {
      setKvDtype("q8_0");
      setMaxTokens(16384);
      setMaxSeqs(8);
    } else {
      setKvDtype("q8_0");
      setMaxTokens(8192);
      setMaxSeqs(2);
    }
  };

  const buildPayload = (): Record<string, unknown> => ({
    ...(editingId ? { deployment_id: editingId } : {}),
    alias,
    engine,
    model_id: modelId,
    device_pool: selectedDevices,
    max_tokens_per_seq: maxTokens,
    max_num_seqs: maxSeqs,
    kv_cache_dtype: kvDtype,
    listen_port: listenPort,
    priority,
    startup_policy: startupPolicy,
    wake_policy: wakePolicy,
    mutex_group: mutexGroup.trim(),
    aimee_native: selectedModel?.aimee_native_adapter_id ? aimeePolicy : { enabled: false },
  });

  const runPreview = async (): Promise<void> => {
    try {
      const res = await api.previewDeployment(buildPayload());
      setPreview(res);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const saveDeployment = async (): Promise<void> => {
    try {
      if (editingId) {
        await api.updateDeployment(editingId, buildPayload());
        toast.success(`Updated deployment "${alias}" (new immutable revision saved)`);
        setEditingId(null);
      } else {
        await api.createDeployment(buildPayload());
        toast.success(`Saved deployment "${alias}"`);
      }
      setPreview(null);
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const adoptLegacyRadiance = async (): Promise<void> => {
    try {
      const res = await api.adoptLegacyRadiance(false);
      toast.success(`Adopted legacy Radiance config (backup: ${String(res.snapshot_path ?? "saved")})`);
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const loadDeploymentLogs = async (dep: DeploymentItem): Promise<void> => {
    try {
      const res = await api.deploymentLogs(dep.id, 120);
      setLogsView({ dep, text: res.logs });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const handleClone = async (dep: DeploymentItem): Promise<void> => {
    try {
      const res = await api.cloneDeployment(dep.id, `${dep.alias}-copy-${Date.now().toString().slice(-3)}`);
      toast.success(`Cloned "${dep.alias}" as "${res.deployment.alias}"`);
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const columns: Column<DeploymentItem>[] = [
    { key: "alias", label: "Alias" },
    { key: "engine", label: "Engine" },
    {
      key: "device_pool",
      label: "Devices (PCI BDF)",
      render: (d) => <span className="sg-mono">{d.device_pool.join(", ") || "cpu"}</span>,
    },
    {
      key: "priority",
      label: "Priority / Mutex",
      render: (d) => (
        <span className="sg-mono">
          p{d.priority}
          {d.mutex_group ? ` · ${d.mutex_group}` : ""}
        </span>
      ),
    },
    {
      key: "runtime",
      label: "State",
      render: (d) => (
        <Badge
          label={d.runtime?.readiness ?? d.desired_state}
          variant={
            d.runtime?.readiness === "ready"
              ? "success"
              : d.runtime?.readiness === "queued"
                ? "warning"
                : d.runtime?.readiness === "failed"
                  ? "error"
                  : "neutral"
          }
        />
      ),
    },
    {
      key: "aimee",
      label: "Aimee Native",
      render: (d) =>
        d.runtime?.aimee_native_unit ? (
          <Badge label={d.runtime.aimee_native_health} variant="info" />
        ) : (
          <span className="sg-muted">off</span>
        ),
    },
    {
      key: "actions",
      label: "Actions",
      render: (d) => (
        <div className="sg-actions">
          <Button
            size="sm"
            variant="primary"
            disabled={!mutationsEnabled || d.runtime?.readiness === "ready"}
            onClick={() =>
              void api
                .startDeployment(d.id, false, true)
                .then((res) => {
                  toast.success(res.queued ? `Queued ${d.alias} (awaiting resources)` : `Started ${d.alias}`);
                  return state.refresh();
                })
                .catch((err) => toast.error(err instanceof Error ? err.message : String(err)))
            }
          >
            Start
          </Button>
          <Button
            size="sm"
            disabled={!mutationsEnabled || d.runtime?.readiness !== "ready"}
            onClick={() => setConfirmAction({ kind: "restart", dep: d })}
          >
            Restart
          </Button>
          <Button
            size="sm"
            disabled={!mutationsEnabled || d.runtime?.readiness !== "ready"}
            onClick={() => setConfirmAction({ kind: "drain", dep: d })}
          >
            Drain/Stop
          </Button>
          <Button
            size="sm"
            onClick={() =>
              void api
                .deploymentHealth(d.id)
                .then((res) => {
                  if (res.fail_closed_503) {
                    toast.error(`${d.alias}: Aimee Native bridge failed closed (HTTP 503)`);
                  } else {
                    const rt = res.runtime as Record<string, unknown> | undefined;
                    toast.success(`${d.alias}: readiness=${String(rt?.readiness ?? "unknown")}`);
                  }
                  return state.refresh();
                })
                .catch((err) => toast.error(err instanceof Error ? err.message : String(err)))
            }
          >
            Probe Health
          </Button>
          <Button size="sm" onClick={() => void loadDeploymentLogs(d)}>
            Logs
          </Button>
          <Button size="sm" onClick={() => loadForEdit(d)}>
            Edit
          </Button>
          <Button size="sm" disabled={!mutationsEnabled} onClick={() => void handleClone(d)}>
            Clone
          </Button>
          <Button
            size="sm"
            disabled={!mutationsEnabled || d.revision <= 1}
            onClick={() => setConfirmAction({ kind: "rollback", dep: d })}
          >
            Rollback (r{d.revision})
          </Button>
          <Button
            size="sm"
            variant="danger"
            disabled={!mutationsEnabled || d.runtime?.readiness === "ready"}
            onClick={() => setConfirmAction({ kind: "delete", dep: d })}
          >
            Delete
          </Button>
        </div>
      ),
    },
  ];

  const diffPreview = preview
    ? JSON.stringify((preview.launch_spec as Record<string, unknown> | undefined)?.effective_config ?? preview, null, 2)
        .split("\n")
        .map((line) => `+ ${line}`)
        .join("\n")
    : "";

  const previewAdmission = preview?.admission as
    | {
        admitted?: boolean;
        bottlenecks?: Array<Record<string, unknown>>;
        alternatives?: string[];
      }
    | undefined;

  const legacyPresent = Boolean(state.data?.legacyRadiance?.present);

  return (
    <div className="sg-page">
      <PageHeader title="Deployments" count={state.data?.deps.length ?? 0} status={formatPollStatus(state)} />

      {legacyPresent && (
        <div className="sg-banner warn">
          <div className="sg-actions" style={{ justifyContent: "space-between" }}>
            <span>
              Detected existing unmanaged <span className="sg-mono">/etc/smoothllm/radiance.yaml</span>. Adopt
              non-destructively with an automatic backup snapshot without clobbering sibling models.
            </span>
            <Button size="sm" disabled={!mutationsEnabled} onClick={() => void adoptLegacyRadiance()}>
              Adopt Legacy Radiance
            </Button>
          </div>
        </div>
      )}

      <Panel title={editingId ? `Edit Managed Deployment (${editingId})` : "Create & Validate Managed Deployment"}>
        <div className="sg-stack">
          <div className="sg-form-grid">
            <Field label="Deployment Alias">
              <input className="sg-input" value={alias} onChange={(e) => setAlias(e.target.value)} />
            </Field>
            <Field label="Engine">
              <select
                className="sg-select"
                value={engine}
                onChange={(e) => setEngine(e.target.value as "smoothinfer" | "llamacpp" | "radiance")}
              >
                <option value="smoothinfer">Smoothinfer (Native Heterogeneous + NPU + 3-Slot Banks)</option>
                <option value="radiance">smooth-radiance (AMD/CUDA)</option>
                <option value="llamacpp">llama.cpp (GGUF)</option>
              </select>
            </Field>
            <Field label="Model">
              <select className="sg-select" value={modelId} onChange={(e) => handleModelSelect(e.target.value)}>
                <option value="">Select model...</option>
                {(state.data?.models ?? []).map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name} ({m.id})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Wake Policy">
              <select className="sg-select" value={wakePolicy} onChange={(e) => setWakePolicy(e.target.value)}>
                <option value="restore_on_wake">Restore on wake</option>
                <option value="keep_stopped">Keep stopped after sleep</option>
              </select>
            </Field>
          </div>

          <div className="sg-actions">
            <span className="sg-muted">Presets:</span>
            <Button size="sm" onClick={() => applyPreset("balanced")}>Balanced</Button>
            <Button size="sm" onClick={() => applyPreset("quality")}>Quality (Q8 KV)</Button>
            <Button size="sm" onClick={() => applyPreset("speed")}>Speed (Low Latency)</Button>
            <Button size="sm" onClick={() => applyPreset("context")}>Long Context (128K)</Button>
            <Button size="sm" onClick={() => applyPreset("concurrency")}>High Concurrency (c=8)</Button>
          </div>

          <AimeeNativeCheckbox
            supported={Boolean(selectedModel?.aimee_native_adapter_id)}
            adapterId={selectedModel?.aimee_native_adapter_id ?? null}
            qualificationTier={
              ((selectedModel?.metadata?.aimee_native_match as Record<string, unknown> | undefined)
                ?.qualification_tier as string | undefined) ?? undefined
            }
            policy={aimeePolicy}
            onChange={setAimeePolicy}
          />

          <Disclosure summary="Advanced placement, priority, mutex group, context, KV cache, and effective config">
            <div className="sg-stack">
              <div className="sg-form-grid">
                <Field label="Context per Slot (max_tokens_per_seq)">
                  <input
                    className="sg-input"
                    type="number"
                    value={maxTokens}
                    onChange={(e) => setMaxTokens(Number(e.target.value) || 8192)}
                  />
                </Field>
                <Field label="Concurrent Slots (max_num_seqs)">
                  <input
                    className="sg-input"
                    type="number"
                    value={maxSeqs}
                    onChange={(e) => setMaxSeqs(Number(e.target.value) || 1)}
                  />
                </Field>
                <Field label="KV Cache Dtype">
                  <select className="sg-select" value={kvDtype} onChange={(e) => setKvDtype(e.target.value)}>
                    <option value="nvfp4">nvfp4 (Smoothinfer FP4 KV)</option>
                    <option value="q8_0">q8_0</option>
                    <option value="i8">i8</option>
                    <option value="i6r">i6r</option>
                    <option value="i4r">i4r</option>
                    <option value="f16">f16</option>
                    <option value="bf16">bf16</option>
                    <option value="fp8">fp8</option>
                  </select>
                </Field>
                <Field label="Loopback Listen Port">
                  <input
                    className="sg-input"
                    type="number"
                    value={listenPort}
                    onChange={(e) => setListenPort(Number(e.target.value) || 8000)}
                  />
                </Field>
                <Field label="Scheduler Priority (higher runs first)">
                  <input
                    className="sg-input"
                    type="number"
                    min={1}
                    max={100}
                    value={priority}
                    onChange={(e) => setPriority(Number(e.target.value) || 50)}
                  />
                </Field>
                <Field label="Startup Policy">
                  <select
                    className="sg-select"
                    value={startupPolicy}
                    onChange={(e) => setStartupPolicy(e.target.value)}
                  >
                    <option value="manual">Manual</option>
                    <option value="startup">On Host Startup</option>
                    <option value="on_demand">On Demand (Wake)</option>
                  </select>
                </Field>
                <Field label="Mutual-Exclusion Group (optional)">
                  <input
                    className="sg-input"
                    placeholder="primary-llm-slot"
                    value={mutexGroup}
                    onChange={(e) => setMutexGroup(e.target.value)}
                  />
                </Field>
              </div>
              <Field label="Target GPU Pool (stable PCI BDF)">
                <div className="sg-actions">
                  {(state.data?.inv.devices ?? []).map((dev) => (
                    <label key={dev.device_id} className="sg-actions">
                      <input
                        type="checkbox"
                        checked={selectedDevices.includes(dev.device_id)}
                        onChange={() => toggleDevice(dev.device_id)}
                      />
                      <span className="sg-mono">
                        {dev.device_id} ({dev.vendor} {dev.arch ?? "unknown"})
                      </span>
                    </label>
                  ))}
                </div>
              </Field>
            </div>
          </Disclosure>

          <div className="sg-actions">
            <Button disabled={!modelId} onClick={() => void runPreview()}>
              Dry-Run Resource &amp; Config Preview
            </Button>
            <Button
              variant="primary"
              disabled={!mutationsEnabled || !modelId}
              onClick={() => void saveDeployment()}
            >
              {editingId ? "Update Deployment" : "Save Deployment"}
            </Button>
            {editingId && (
              <Button onClick={resetDraft}>
                Cancel Edit
              </Button>
            )}
          </div>

          {preview && (
            <div className="sg-stack">
              <div className={`sg-banner ${preview.valid ? "" : "error"}`}>
                <strong>
                  {preview.valid ? "Validation & per-device admission passed" : "Validation or admission conflict detected"}
                </strong>
                {previewAdmission?.alternatives && previewAdmission.alternatives.length > 0 && (
                  <div className="sg-muted">{previewAdmission.alternatives.join(" · ")}</div>
                )}
              </div>
              <DiffViewer diff={diffPreview} maxHeight={260} />
            </div>
          )}
        </div>
      </Panel>

      <Panel title="Managed Deployments" count={state.data?.deps.length ?? 0}>
        <DataTable
          columns={columns}
          rows={state.data?.deps ?? []}
          rowKey={(d) => d.id}
          empty={<EmptyState inline message="No managed deployments. Create a deployment above or adopt legacy Radiance." />}
        />
      </Panel>

      {logsView && (
        <Panel title={`Service Logs: ${logsView.dep.alias}`}>
          <div className="sg-stack">
            <div className="sg-actions" style={{ justifyContent: "space-between" }}>
              <span className="sg-mono">{logsView.dep.id}</span>
              <Button size="sm" onClick={() => setLogsView(null)}>
                Close
              </Button>
            </div>
            <LogViewer
              title={`systemd journal (${logsView.dep.alias})`}
              logs={logsView.text}
              redacted
              onRefresh={() => void loadDeploymentLogs(logsView.dep)}
            />
          </div>
        </Panel>
      )}

      <ConfirmDialog
        visible={confirmAction !== null}
        title={
          confirmAction?.kind === "drain"
            ? "Drain and Stop Deployment"
            : confirmAction?.kind === "restart"
              ? "Restart Deployment"
              : confirmAction?.kind === "rollback"
                ? "Rollback Deployment Revision"
                : "Delete Deployment"
        }
        message={
          confirmAction?.kind === "drain"
            ? `Gracefully drain and stop "${confirmAction.dep.alias}" (stops Aimee Native bridge before upstream engine)?`
            : confirmAction?.kind === "restart"
              ? `Gracefully drain, stop, and restart "${confirmAction.dep.alias}"?`
              : confirmAction?.kind === "rollback"
                ? `Roll back "${confirmAction.dep.alias}" to the previous immutable config revision?`
                : `Delete stopped deployment "${confirmAction?.dep.alias ?? ""}"?`
        }
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          const act = confirmAction;
          setConfirmAction(null);
          if (!act) return;
          const run =
            act.kind === "drain"
              ? api.stopDeployment(act.dep.id, true)
              : act.kind === "restart"
                ? api.restartDeployment(act.dep.id, true, false)
                : act.kind === "rollback"
                  ? api.rollbackDeployment(act.dep.id)
                  : api.deleteDeployment(act.dep.id);
          void run
            .then(() => {
              toast.success(`${act.kind} completed for ${act.dep.alias}`);
              return state.refresh();
            })
            .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
        }}
      />
    </div>
  );
}
