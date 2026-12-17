import React, { useState } from "react";
import {
  Badge,
  Button,
  ConfirmDialog,
  DataTable,
  Disclosure,
  EmptyState,
  Field,
  KeyValue,
  PageHeader,
  Panel,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { AimeeNativePolicyInput, api, ModelItem } from "../api";
import { AimeeNativeCheckbox } from "../components/AimeeNativeCheckbox";
import { formatPollStatus, usePolledResource } from "../hooks/usePolledResource";

const SUPPORTED_HINTS = ["gemma4-e2b", "gemma4-e4b", "gemma4-12b", "gemma4-26b", "qwen3-8-27b", "qwen4-35b-a3b"];

function detectHintSupport(text: string): string | null {
  const norm = text.toLowerCase().replace(/[^a-z0-9]+/g, "-");
  return SUPPORTED_HINTS.find((id) => norm.includes(id)) ?? null;
}

function fmtGiB(bytes: unknown): string {
  if (typeof bytes !== "number") return "unknown";
  return `${(bytes / (1024 ** 3)).toFixed(2)} GiB`;
}

export function ModelsPage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(
    async () => {
      const [models, artifacts] = await Promise.all([api.models(), api.artifacts()]);
      return { models: models.models, artifacts };
    },
    10000
  );

  // Separate local form drafts so background polling never overwrites user input
  const [localPath, setLocalPath] = useState("");
  const [localName, setLocalName] = useState("");
  const [sourceUri, setSourceUri] = useState("");
  const [hfToken, setHfToken] = useState("");
  const [aimeePolicy, setAimeePolicy] = useState<AimeeNativePolicyInput>({
    enabled: true,
    store: "all",
    limit_tokens: 6144,
    native_tools: true,
    native_budget_tokens: 16384,
    warm_on_cold: true,
  });
  const [spacePreview, setSpacePreview] = useState<Record<string, unknown> | null>(null);
  const [compatView, setCompatView] = useState<{ model: ModelItem; compatibility: Record<string, unknown> } | null>(
    null
  );
  const [deleteTarget, setDeleteTarget] = useState<ModelItem | null>(null);
  const [confirmReclaim, setConfirmReclaim] = useState<Record<string, unknown> | null>(null);

  const detectedAdapter = detectHintSupport(`${localName} ${localPath} ${sourceUri}`);

  const handleImport = async (): Promise<void> => {
    try {
      const res = await api.importModel({
        local_path: localPath,
        name: localName || undefined,
        metadata: detectedAdapter ? { aimee_native_default_policy: aimeePolicy } : undefined,
      });
      toast.success(`Imported ${res.model.name} (${res.model.id})`);
      setLocalPath("");
      setLocalName("");
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const handlePreviewDownload = async (): Promise<void> => {
    try {
      const res = await api.downloadModel({
        source_uri: sourceUri,
        name: localName || undefined,
        hf_token: hfToken || undefined,
        dry_run: true,
      });
      setSpacePreview({ kind: "download", ...res });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const handleDownload = async (): Promise<void> => {
    try {
      const res = await api.downloadModel({
        source_uri: sourceUri,
        name: localName || undefined,
        hf_token: hfToken || undefined,
        metadata: detectedAdapter ? { aimee_native_default_policy: aimeePolicy } : undefined,
        async: true,
      });
      const op = res.operation as { id?: string } | undefined;
      toast.success(
        op?.id
          ? `Queued resumable download (${op.id}); monitor progress in Operations`
          : "Model download queued"
      );
      setSourceUri("");
      setHfToken("");
      setSpacePreview(null);
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const handlePreviewPrepare = async (model: ModelItem, engine: "radiance" | "strata"): Promise<void> => {
    try {
      const res = await api.prepareArtifact(model.id, { engine, dry_run: true });
      setSpacePreview({ kind: `prepare:${engine}`, model_name: model.name, ...res });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const handlePrepare = async (model: ModelItem, engine: "radiance" | "strata"): Promise<void> => {
    try {
      const res = await api.prepareArtifact(model.id, { engine, async: true });
      const op = res.operation as { id?: string } | undefined;
      toast.success(
        res.cached
          ? `Reused cached ${engine} artifact`
          : `Queued ${engine} artifact preparation${op?.id ? ` (${op.id})` : ""}`
      );
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const handleInspectCompat = async (model: ModelItem): Promise<void> => {
    try {
      const res = await api.modelCompatibility(model.id);
      setCompatView({ model, compatibility: res.compatibility });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const handlePreviewReclaim = async (): Promise<void> => {
    try {
      const res = await api.reclaimArtifacts(true);
      setConfirmReclaim(res);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const columns: Column<ModelItem>[] = [
    { key: "name", label: "Model" },
    { key: "architecture", label: "Architecture" },
    {
      key: "size_bytes",
      label: "Size",
      align: "right",
      render: (m) => `${(m.size_bytes / (1024 ** 3)).toFixed(2)} GiB`,
    },
    {
      key: "aimee_native_adapter_id",
      label: "Aimee Native",
      render: (m) =>
        m.aimee_native_adapter_id ? (
          <Badge label={`${m.aimee_native_adapter_id} (default ON)`} variant="success" />
        ) : (
          <Badge label="Standard" variant="neutral" />
        ),
    },
    {
      key: "actions",
      label: "Actions",
      render: (m) => (
        <div className="sg-actions">
          <Button size="sm" onClick={() => void handleInspectCompat(m)}>
            Compatibility
          </Button>
          <Button size="sm" disabled={!mutationsEnabled} onClick={() => void handlePreviewPrepare(m, "radiance")}>
            Preview RAD
          </Button>
          <Button size="sm" disabled={!mutationsEnabled} onClick={() => void handlePrepare(m, "radiance")}>
            Prepare RAD
          </Button>
          <Button size="sm" disabled={!mutationsEnabled} onClick={() => void handlePreviewPrepare(m, "strata")}>
            Preview Strata
          </Button>
          <Button size="sm" disabled={!mutationsEnabled} onClick={() => void handlePrepare(m, "strata")}>
            Prepare Strata
          </Button>
          <Button size="sm" variant="danger" disabled={!mutationsEnabled} onClick={() => setDeleteTarget(m)}>
            Delete
          </Button>
        </div>
      ),
    },
  ];

  return (
    <div className="sg-page">
      <PageHeader
        title="Models"
        count={state.data?.models.length ?? 0}
        status={formatPollStatus(state)}
        actions={
          <Button size="sm" disabled={!mutationsEnabled} onClick={() => void handlePreviewReclaim()}>
            Reclaim Unused Artifacts
          </Button>
        }
      />

      <Panel title="Import Local Model or Download from Hugging Face">
        <div className="sg-stack">
          <div className="sg-form-grid">
            <Field label="Local File / Directory / Sharded GGUF Path">
              <input
                className="sg-input"
                placeholder="/var/lib/smoothllm/models/qwen4-35b-a3b.gguf"
                value={localPath}
                onChange={(e) => setLocalPath(e.target.value)}
              />
            </Field>
            <Field label="Display Name (optional)">
              <input
                className="sg-input"
                placeholder="Qwen4 35B A3B"
                value={localName}
                onChange={(e) => setLocalName(e.target.value)}
              />
            </Field>
            <Field label="Remote URI (hf://owner/repo/file or https://...)">
              <input
                className="sg-input"
                placeholder="hf://org/gemma4-e4b/gemma4-e4b-q8_0.gguf"
                value={sourceUri}
                onChange={(e) => setSourceUri(e.target.value)}
              />
            </Field>
            <Field label="Gated Access Token (optional; never stored or logged)">
              <input
                className="sg-input"
                type="password"
                value={hfToken}
                onChange={(e) => setHfToken(e.target.value)}
              />
            </Field>
          </div>

          <AimeeNativeCheckbox
            supported={detectedAdapter !== null}
            adapterId={detectedAdapter}
            policy={aimeePolicy}
            onChange={setAimeePolicy}
          />

          <div className="sg-actions">
            <Button
              variant="primary"
              disabled={!mutationsEnabled || !localPath.trim()}
              onClick={() => void handleImport()}
            >
              Import Local
            </Button>
            <Button
              disabled={!mutationsEnabled || !sourceUri.trim()}
              onClick={() => void handlePreviewDownload()}
            >
              Preview Disk Space
            </Button>
            <Button
              disabled={!mutationsEnabled || !sourceUri.trim()}
              onClick={() => void handleDownload()}
            >
              Download &amp; Import (Async)
            </Button>
          </div>

          {spacePreview && (
            <div className="sg-banner">
              <div className="sg-stack">
                <strong>Space &amp; Staging Preview ({String(spacePreview.kind ?? "job")})</strong>
                <KeyValue label="Target Path" value={String(spacePreview.target_path ?? "—")} mono />
                <KeyValue label="Available Disk" value={fmtGiB(spacePreview.available_disk_bytes)} />
                {spacePreview.projected_disk_bytes !== undefined && (
                  <KeyValue label="Projected Artifact Size" value={fmtGiB(spacePreview.projected_disk_bytes)} />
                )}
                {typeof spacePreview.partial_resume_bytes === "number" && spacePreview.partial_resume_bytes > 0 && (
                  <KeyValue label="Resumable Partial Offset" value={fmtGiB(spacePreview.partial_resume_bytes)} />
                )}
              </div>
            </div>
          )}
        </div>
      </Panel>

      <Panel title="Model Library" count={state.data?.models.length ?? 0}>
        <DataTable
          columns={columns}
          rows={state.data?.models ?? []}
          rowKey={(m) => m.id}
          empty={<EmptyState inline message="No models registered. Import a local GGUF/RAD checkpoint or download one above." />}
        />
      </Panel>

      {compatView && (
        <Panel title={`Engine Compatibility: ${compatView.model.name}`}>
          <div className="sg-stack">
            <div className="sg-actions" style={{ justifyContent: "space-between" }}>
              <span className="sg-mono">{compatView.model.id}</span>
              <Button size="sm" onClick={() => setCompatView(null)}>
                Close
              </Button>
            </div>
            <Disclosure summary="Per-engine capability & Aimee Native inspection" defaultOpen>
              <pre className="sg-log-pre">{JSON.stringify(compatView.compatibility, null, 2)}</pre>
            </Disclosure>
          </div>
        </Panel>
      )}

      <ConfirmDialog
        visible={deleteTarget !== null}
        title="Delete Model"
        message={`Delete model "${deleteTarget?.name ?? ""}"? Models referenced by deployments are protected.`}
        confirmText="Delete"
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => {
          const target = deleteTarget;
          setDeleteTarget(null);
          if (!target) return;
          void api
            .deleteModel(target.id)
            .then(() => {
              toast.success(`Deleted ${target.name}`);
              return state.refresh();
            })
            .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
        }}
      />

      <ConfirmDialog
        visible={confirmReclaim !== null}
        title="Reclaim Unreferenced Derived Artifacts"
        message={`Reclaim ${String(confirmReclaim?.reclaimable_count ?? 0)} unreferenced artifact(s) freeing ${fmtGiB(confirmReclaim?.reclaimable_bytes)}? Artifacts referenced by active deployments remain protected.`}
        confirmText="Reclaim"
        onCancel={() => setConfirmReclaim(null)}
        onConfirm={() => {
          setConfirmReclaim(null);
          void api
            .reclaimArtifacts(false)
            .then((res) => {
              toast.success(`Reclaimed ${String(res.removed_count ?? 0)} unreferenced artifact(s)`);
              return state.refresh();
            })
            .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
        }}
      />
    </div>
  );
}
