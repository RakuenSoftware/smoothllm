import React, { useState } from "react";
import {
  Badge,
  Button,
  ConfirmDialog,
  DataTable,
  Disclosure,
  EmptyState,
  Field,
  PageHeader,
  Panel,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api } from "../api";
import { formatPollStatus, usePolledResource } from "../hooks/usePolledResource";

export function BenchmarksPage({ mutationsEnabled = false }: { mutationsEnabled?: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(
    async () => {
      const [benches, models] = await Promise.all([api.benchmarks(), api.models()]);
      return { benches, models: models.models };
    },
    15000
  );

  const [modelId, setModelId] = useState("");
  const [preference, setPreference] = useState<"throughput" | "latency" | "efficiency" | "long_context">("throughput");
  const [overrideEngine, setOverrideEngine] = useState("");
  const [recommendation, setRecommendation] = useState<Record<string, unknown> | null>(null);

  const [runEngine, setRunEngine] = useState<"radiance" | "llamacpp" | "strata">("radiance");
  const [runProfile, setRunProfile] = useState("short_ctx_single");
  const [conflictConfirm, setConflictConfirm] = useState<Array<Record<string, unknown>> | null>(null);
  const [recordTokS, setRecordTokS] = useState("65.0");
  const [recordArch, setRecordArch] = useState("gfx1100");
  const [selectedFile, setSelectedFile] = useState<{ name: string; payload: Record<string, unknown> } | null>(null);

  const runRecommend = async (): Promise<void> => {
    try {
      const res = await api.recommendEngine({
        model_id: modelId,
        preference,
        ...(overrideEngine ? { manual_override_engine: overrideEngine } : {}),
      });
      setRecommendation(res);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const inspectFile = async (filename: string): Promise<void> => {
    try {
      const payload = await api.benchmarkDetail(filename);
      setSelectedFile({ name: filename, payload });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const requestBenchmarkRun = async (): Promise<void> => {
    try {
      const check = await api.runBenchmark({
        engine: runEngine,
        model_id: modelId,
        profile: runProfile,
        dry_run: true,
      });
      const conflicts = (check.active_deployment_conflicts as Array<Record<string, unknown>> | undefined) ?? [];
      if (conflicts.length > 0) {
        setConflictConfirm(conflicts);
        return;
      }
      const res = await api.runBenchmark({
        engine: runEngine,
        model_id: modelId,
        profile: runProfile,
        dry_run: false,
      });
      const op = res.operation as { id?: string } | undefined;
      toast.success(`Queued benchmark ${runProfile} on ${runEngine}${op?.id ? ` (${op.id})` : ""}`);
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const recordMeasured = async (): Promise<void> => {
    try {
      await api.recordBenchmark({
        engine: runEngine,
        model_id: modelId,
        hardware_arch: recordArch,
        profile: runProfile,
        measured: true,
        metrics: { decode_tok_s: Number(recordTokS) || 0 },
      });
      toast.success(`Recorded measured benchmark for ${runEngine}`);
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const candidateCols: Column<Record<string, unknown>>[] = [
    { key: "engine_id", label: "Engine" },
    {
      key: "qualification_tier",
      label: "Qualification Tier",
      render: (c) => (
        <Badge
          label={String(c.qualification_tier ?? "upstream_supported")}
          variant={c.qualification_tier === "physically_qualified" ? "success" : "info"}
        />
      ),
    },
    {
      key: "evidence_status",
      label: "Evidence",
      render: (c) => (
        <Badge
          label={String(c.evidence_status ?? "no_measured_data")}
          variant={c.evidence_status === "measured" ? "success" : "warning"}
        />
      ),
    },
    {
      key: "measured_decode_tok_s",
      label: "Measured tok/s",
      align: "right",
      render: (c) => (typeof c.measured_decode_tok_s === "number" ? c.measured_decode_tok_s.toFixed(1) : "—"),
    },
    {
      key: "eligible",
      label: "Admitted",
      render: (c) => <Badge label={c.eligible ? "eligible" : "blocked"} variant={c.eligible ? "success" : "error"} />,
    },
  ];

  const fileCols: Column<Record<string, unknown>>[] = [
    { key: "file", label: "Result File", render: (r) => <span className="sg-mono">{String(r.file ?? "")}</span> },
    { key: "model", label: "Model" },
    { key: "kernel", label: "Kernel" },
    { key: "result_count", label: "Samples", align: "right" },
    { key: "timestamp_utc", label: "Timestamp (UTC)" },
    {
      key: "actions",
      label: "Inspect",
      render: (r) => (
        <Button size="sm" onClick={() => void inspectFile(String(r.file ?? ""))}>
          Raw JSON
        </Button>
      ),
    },
  ];

  const managedCols: Column<Record<string, unknown>>[] = [
    { key: "engine", label: "Engine" },
    { key: "model_id", label: "Model ID" },
    { key: "hardware_arch", label: "Hardware" },
    {
      key: "measured",
      label: "Evidence",
      render: (r) => (
        <Badge label={r.measured ? "measured" : "target only"} variant={r.measured ? "success" : "warning"} />
      ),
    },
    {
      key: "metrics",
      label: "Decode tok/s",
      align: "right",
      render: (r) => {
        const m = r.metrics as Record<string, unknown> | undefined;
        return m?.decode_tok_s !== undefined ? String(m.decode_tok_s) : "—";
      },
    },
  ];

  const candidates = (recommendation?.candidates as Array<Record<string, unknown>> | undefined) ?? [];

  return (
    <div className="sg-page">
      <PageHeader title="Benchmarks & Engine Recommendation" status={formatPollStatus(state)} />

      <Panel title="Benchmark-Driven Engine Recommender (Measured Evidence Only)">
        <div className="sg-stack">
          <div className="sg-form-grid">
            <Field label="Model">
              <select className="sg-select" value={modelId} onChange={(e) => setModelId(e.target.value)}>
                <option value="">Select model...</option>
                {(state.data?.models ?? []).map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name} ({m.id})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Optimization Preference">
              <select
                className="sg-select"
                value={preference}
                onChange={(e) =>
                  setPreference(e.target.value as "throughput" | "latency" | "efficiency" | "long_context")
                }
              >
                <option value="throughput">Decode Throughput (tok/s)</option>
                <option value="latency">Low Latency (TTFT p50)</option>
                <option value="efficiency">Power Efficiency (tok/J)</option>
                <option value="long_context">Long Context Throughput</option>
              </select>
            </Field>
            <Field label="Manual Engine Override (optional)">
              <select
                className="sg-select"
                value={overrideEngine}
                onChange={(e) => setOverrideEngine(e.target.value)}
              >
                <option value="">Automatic (measured + capability rank)</option>
                <option value="radiance">Radiance</option>
                <option value="llamacpp">llama.cpp</option>
                <option value="strata">Strata</option>
              </select>
            </Field>
          </div>
          <div className="sg-actions">
            <Button variant="primary" disabled={!modelId} onClick={() => void runRecommend()}>
              Evaluate Engines
            </Button>
          </div>
          {recommendation && (
            <div className="sg-stack">
              <div className="sg-banner">
                Recommended ({String(recommendation.preference ?? preference)}):{" "}
                <strong>{String(recommendation.recommended_engine ?? "none")}</strong>{" "}
                <Badge
                  label={String(recommendation.evidence_status ?? "no_measured_data")}
                  variant={recommendation.evidence_status === "measured" ? "success" : "warning"}
                />
              </div>
              {candidates.length > 0 && (
                <DataTable columns={candidateCols} rows={candidates} rowKey={(c) => String(c.engine_id)} />
              )}
            </div>
          )}
        </div>
      </Panel>

      <Panel title="Run Managed Benchmark Suite or Record Measurement (0.5-managed-engines)">
        <div className="sg-stack">
          <div className="sg-form-grid">
            <Field label="Engine">
              <select
                className="sg-select"
                value={runEngine}
                onChange={(e) => setRunEngine(e.target.value as "radiance" | "llamacpp" | "strata")}
              >
                <option value="radiance">Radiance</option>
                <option value="llamacpp">llama.cpp</option>
                <option value="strata">Strata</option>
              </select>
            </Field>
            <Field label="Benchmark Profile">
              <select className="sg-select" value={runProfile} onChange={(e) => setRunProfile(e.target.value)}>
                <option value="short_ctx_single">short_ctx_single (pp512 / tg128)</option>
                <option value="long_ctx_64k">long_ctx_64k (64K context)</option>
                <option value="concurrent_agentic_c8">concurrent_agentic_c8 (8 slots)</option>
                <option value="aimee_native_warm_bank">aimee_native_warm_bank (4 slots + native banks)</option>
              </select>
            </Field>
            <Field label="Hardware Arch">
              <input className="sg-input" value={recordArch} onChange={(e) => setRecordArch(e.target.value)} />
            </Field>
            <Field label="Measured Decode tok/s (for manual record)">
              <input className="sg-input" type="number" step="0.1" value={recordTokS} onChange={(e) => setRecordTokS(e.target.value)} />
            </Field>
          </div>
          <div className="sg-actions">
            <Button
              variant="primary"
              disabled={!mutationsEnabled || !modelId}
              onClick={() => void requestBenchmarkRun()}
            >
              Queue Suite Run
            </Button>
            <Button disabled={!mutationsEnabled || !modelId} onClick={() => void recordMeasured()}>
              Record Measured Result
            </Button>
          </div>
        </div>
      </Panel>

      <Panel title="Managed Benchmarks (SQLite)" count={state.data?.benches.managed_benchmarks?.length ?? 0}>
        <DataTable
          columns={managedCols}
          rows={state.data?.benches.managed_benchmarks ?? []}
          rowKey={(r) => String(r.id)}
          empty={<EmptyState inline message="No managed benchmarks yet. Measured runs distinguish verified evidence from targets." />}
        />
      </Panel>

      <Panel title="Exported Suite Results" count={state.data?.benches.benchmarks.length ?? 0}>
        <DataTable
          columns={fileCols}
          rows={state.data?.benches.benchmarks ?? []}
          rowKey={(r) => String(r.file)}
          empty={<EmptyState inline message="No exported benchmark files. Run smoothllm-bench to export JSON results." />}
        />
      </Panel>

      {selectedFile && (
        <Panel title={`Raw Benchmark JSON: ${selectedFile.name}`}>
          <div className="sg-stack">
            <div className="sg-actions" style={{ justifyContent: "flex-end" }}>
              <Button size="sm" onClick={() => setSelectedFile(null)}>
                Close
              </Button>
            </div>
            <Disclosure summary="Inspect full benchmark record" defaultOpen>
              <pre className="sg-log-pre">{JSON.stringify(selectedFile.payload, null, 2)}</pre>
            </Disclosure>
          </div>
        </Panel>
      )}

      <ConfirmDialog
        visible={conflictConfirm !== null}
        title="Active Deployment Contention Detected"
        message={`${conflictConfirm?.length ?? 0} active deployment(s) are running and may distort benchmark measurements. Queue benchmark anyway?`}
        confirmText="Queue Anyway"
        onCancel={() => setConflictConfirm(null)}
        onConfirm={() => {
          setConflictConfirm(null);
          void api
            .runBenchmark({
              engine: runEngine,
              model_id: modelId,
              profile: runProfile,
              dry_run: false,
              force: true,
            })
            .then(() => {
              toast.success(`Queued benchmark ${runProfile} on ${runEngine}`);
              return state.refresh();
            })
            .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
        }}
      />
    </div>
  );
}
