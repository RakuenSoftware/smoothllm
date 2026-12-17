import React, { useState } from "react";
import {
  Badge,
  Button,
  DataTable,
  EmptyState,
  Field,
  PageHeader,
  Panel,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api } from "../api";
import { usePolledResource } from "../hooks/usePolledResource";

export function BenchmarksPage(): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(
    async () => {
      const [benches, models] = await Promise.all([api.benchmarks(), api.models()]);
      return { benches, models: models.models };
    },
    15000
  );

  const [modelId, setModelId] = useState("");
  const [overrideEngine, setOverrideEngine] = useState("");
  const [recommendation, setRecommendation] = useState<Record<string, unknown> | null>(null);

  const runRecommend = async (): Promise<void> => {
    try {
      const res = await api.recommendEngine({
        model_id: modelId,
        ...(overrideEngine ? { manual_override_engine: overrideEngine } : {}),
      });
      setRecommendation(res);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const fileCols: Column<Record<string, unknown>>[] = [
    { key: "file", label: "Result File", render: (r) => <span className="sg-mono">{String(r.file ?? "")}</span> },
    { key: "model", label: "Model" },
    { key: "kernel", label: "Kernel" },
    { key: "result_count", label: "Samples", align: "right" },
    { key: "timestamp_utc", label: "Timestamp (UTC)" },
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

  return (
    <div className="sg-page">
      <PageHeader title="Benchmarks & Engine Recommendation" />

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
            <div className="sg-banner">
              Recommended: <strong>{String(recommendation.recommended_engine ?? "none")}</strong>{" "}
              <Badge
                label={String(recommendation.evidence_status ?? "no_measured_data")}
                variant={recommendation.evidence_status === "measured" ? "success" : "warning"}
              />
            </div>
          )}
        </div>
      </Panel>

      <Panel title="Managed Benchmarks (SQLite)" count={state.data?.benches.managed_benchmarks?.length ?? 0}>
        <DataTable
          columns={managedCols}
          rows={state.data?.benches.managed_benchmarks ?? []}
          rowKey={(r) => String(r.id)}
          empty={<EmptyState title="No managed benchmarks yet" description="Measured benchmark runs distinguish verified evidence from targets." />}
        />
      </Panel>

      <Panel title="Exported Suite Results" count={state.data?.benches.benchmarks.length ?? 0}>
        <DataTable
          columns={fileCols}
          rows={state.data?.benches.benchmarks ?? []}
          rowKey={(r) => String(r.file)}
          empty={<EmptyState title="No exported benchmark files" description="Run smoothllm-bench to export JSON results." />}
        />
      </Panel>
    </div>
  );
}
