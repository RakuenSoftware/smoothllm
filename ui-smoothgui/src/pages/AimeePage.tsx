import React, { useState } from "react";
import {
  Badge,
  Button,
  DataTable,
  Field,
  KeyValue,
  PageHeader,
  Panel,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api, SupportedAimeeModel } from "../api";
import { usePolledResource } from "../hooks/usePolledResource";

export function AimeePage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(() => api.aimeeStatus(), 10000);

  const [mode, setMode] = useState<"local" | "remote">("local");
  const [endpointHost, setEndpointHost] = useState("127.0.0.1");
  const [endpointPort, setEndpointPort] = useState(8743);

  const saveEnrollment = async (): Promise<void> => {
    try {
      await api.updateAimeeEnrollment({
        mode,
        endpoint_host: endpointHost,
        endpoint_port: endpointPort,
      });
      toast.success("Updated non-secret Aimee enrollment metadata");
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const modelCols: Column<SupportedAimeeModel>[] = [
    { key: "adapter_id", label: "Adapter ID" },
    { key: "display_name", label: "Model" },
    { key: "architecture_summary", label: "Architecture" },
    {
      key: "recommended_prefix_cache_mib",
      label: "Radiance Prefix Cache",
      align: "right",
      render: (m) => `${m.recommended_prefix_cache_mib} MiB`,
    },
    {
      key: "default_qualification_tier",
      label: "Qualification Tier",
      render: (m) => (
        <Badge
          label={m.default_qualification_tier}
          variant={m.default_qualification_tier === "physically_qualified" ? "success" : "info"}
        />
      ),
    },
  ];

  const d = state.data;

  return (
    <div className="sg-page">
      <PageHeader
        title="Aimee & Aimee Native"
        status="First-class Aimee Server + multi-engine aimee-native (serve-radiance, serve-llamacpp, serve-strata)"
      />

      {d?.fail_closed_warning && <div className="sg-banner error">{d.fail_closed_warning}</div>}

      <Panel title="Authority & Package Status">
        <div className="sg-stack">
          <KeyValue
            label="Local Aimee Server"
            value={`${d?.local_server.active_state ?? "unknown"} (mTLS :${d?.local_server.mtls_port ?? 8743} / Web :${d?.local_server.web_port ?? 8443})`}
          />
          <KeyValue
            label="aimee CLI"
            value={d?.cli.installed ? `${d.cli.version ?? "installed"} (${d.cli.binary_path})` : "not installed"}
            mono
          />
          <KeyValue
            label="aimee-native Launcher"
            value={
              d?.native_launcher.installed
                ? `${d.native_launcher.version ?? "installed"} (${d.native_launcher.binary_path})`
                : "not installed"
            }
            mono
          />
          <KeyValue
            label="mTLS Client Profile (0600, non-symlink)"
            value={d?.mtls_profile.enrolled ? "Verified (0600)" : (d?.mtls_profile.issues ?? []).join("; ") || "Not enrolled"}
          />
        </div>
      </Panel>

      <Panel title="Aimee Authority Enrollment (Zero-Secret Metadata)">
        <div className="sg-stack">
          <div className="sg-muted">
            Only non-secret endpoint metadata is saved in SQLite. Client certificates and private keys remain strictly
            under <span className="sg-mono">/var/lib/smoothllm/aimee-client/</span> owned by{" "}
            <span className="sg-mono">smoothllm-aimee-native</span> (mode <span className="sg-mono">0600</span>).
          </div>
          <div className="sg-form-grid">
            <Field label="Authority Mode">
              <select
                className="sg-select"
                value={mode}
                onChange={(e) => setMode(e.target.value as "local" | "remote")}
              >
                <option value="local">Local Appliance Aimee Server (default)</option>
                <option value="remote">Remote Aimee Server / Shared KB</option>
              </select>
            </Field>
            <Field label="Endpoint Hostname">
              <input
                className="sg-input"
                value={endpointHost}
                onChange={(e) => setEndpointHost(e.target.value)}
              />
            </Field>
            <Field label="mTLS Port">
              <input
                className="sg-input"
                type="number"
                value={endpointPort}
                onChange={(e) => setEndpointPort(Number(e.target.value) || 8743)}
              />
            </Field>
          </div>
          <div className="sg-actions">
            <Button variant="primary" disabled={!mutationsEnabled} onClick={() => void saveEnrollment()}>
              Save Enrollment Metadata
            </Button>
          </div>
        </div>
      </Panel>

      <Panel title="Canonical Default-On Supported Models" count={d?.supported_models.length ?? 0}>
        <DataTable
          columns={modelCols}
          rows={d?.supported_models ?? []}
          rowKey={(m) => m.adapter_id}
        />
      </Panel>
    </div>
  );
}
