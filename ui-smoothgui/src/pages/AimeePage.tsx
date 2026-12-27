import React, { useEffect, useState } from "react";
import {
  Badge,
  Button,
  ConfirmDialog,
  DataTable,
  EmptyState,
  Field,
  KeyValue,
  PageHeader,
  Panel,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api, AimeeStatusResponse, SupportedAimeeModel } from "../api";
import { formatPollStatus, usePolledResource } from "../hooks/usePolledResource";

export function AimeePage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(() => api.aimeeStatus(), 10000);

  const [dirty, setDirty] = useState(false);
  const [mode, setMode] = useState<"local" | "remote">("local");
  const [endpointHost, setEndpointHost] = useState("127.0.0.1");
  const [endpointPort, setEndpointPort] = useState(8743);
  const [invitationToken, setInvitationToken] = useState("");
  const [confirmServiceAction, setConfirmServiceAction] = useState<"stop" | "restart" | null>(null);
  const [embedKey, setEmbedKey] = useState(0);

  useEffect(() => {
    const enr = state.data?.enrollment;
    if (!dirty && enr) {
      setMode(enr.mode === "remote" ? "remote" : "local");
      setEndpointHost(enr.endpoint_host || "127.0.0.1");
      setEndpointPort(enr.endpoint_port || 8743);
    }
  }, [dirty, state.data]);

  const saveEnrollment = async (): Promise<void> => {
    try {
      await api.updateAimeeEnrollment({
        mode,
        endpoint_host: endpointHost,
        endpoint_port: endpointPort,
      });
      setDirty(false);
      toast.success("Updated non-secret Aimee enrollment metadata");
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const runEnrollment = async (): Promise<void> => {
    try {
      const token = invitationToken.trim();
      setInvitationToken("");
      const res = await api.enrollAimee({
        mode,
        endpoint_host: endpointHost,
        endpoint_port: endpointPort,
        ...(mode === "remote" ? { invitation_token: token } : {}),
      });
      setDirty(false);
      toast.success(
        res.dry_run
          ? `Validated ${mode} Aimee mTLS enrollment target (${String(res.endpoint ?? endpointHost)})`
          : `Enrolled Aimee mTLS client against ${String(res.endpoint ?? endpointHost)}`
      );
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const runServiceAction = async (action: "start" | "stop" | "restart"): Promise<void> => {
    try {
      const res = await api.controlAimeeService(action, false);
      toast.success(
        res.dry_run
          ? `Dry-run ${action} validated for smoothllm-aimee-server.service`
          : `Sent ${action} to smoothllm-aimee-server.service`
      );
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

  const bridgeCols: Column<AimeeStatusResponse["active_bridges"][number]>[] = [
    { key: "alias", label: "Deployment" },
    { key: "engine", label: "Engine" },
    { key: "unit", label: "Systemd Unit", render: (b) => <span className="sg-mono">{b.unit || "—"}</span> },
    {
      key: "health",
      label: "Bridge Health",
      render: (b) => (
        <Badge
          label={b.health}
          variant={
            b.health === "ready"
              ? "success"
              : b.health === "degraded" || b.health === "fail_closed_503"
                ? "error"
                : "info"
          }
        />
      ),
    },
  ];

  const d = state.data;
  const webUrlPath = d?.local_server.web_url_path ?? "/aimee-app/dashboard";
  const webPort = d?.local_server.web_port ?? 8444;

  return (
    <div className="sg-page">
      <PageHeader
        title="Aimee & Aimee Native"
        status={formatPollStatus(state, "Embedded Aimee Server (/aimee-app) + aimee-native (serve-smoothinfer 3-slot, serve-radiance, serve-llamacpp)")}
      />

      {d?.fail_closed_warning && <div className="sg-banner error">{d.fail_closed_warning}</div>}

      <Panel title="Embedded Aimee UI">
        <div className="sg-stack">
          <div className="sg-actions">
            <Button size="sm" onClick={() => setEmbedKey((k) => k + 1)}>
              Reload Embedded UI
            </Button>
            <a href={webUrlPath} target="_blank" rel="noreferrer" className="sg-muted">
              Open in standalone tab ({webUrlPath})
            </a>
          </div>
          {d?.local_server.active ? (
            <iframe
              key={embedKey}
              src={webUrlPath}
              title="Embedded Aimee UI"
              style={{
                width: "100%",
                minHeight: "720px",
                border: "1px solid var(--sg-border, #2e3440)",
                borderRadius: "6px",
                background: "transparent",
              }}
            />
          ) : (
            <EmptyState
              inline
              message={`Embedded Aimee server is ${d?.local_server.active_state ?? "inactive"}. Start smoothllm-aimee-server.service below to load the embedded Aimee UI (${webUrlPath}).`}
            />
          )}
        </div>
      </Panel>

      <Panel title="Authority & Package Status">
        <div className="sg-stack">
          <KeyValue
            label="Local Aimee Embedded Server"
            value={
              <span>
                {d?.local_server.active_state ?? "unknown"} (profile:{" "}
                {d?.local_server.deployment_profile ?? "embedded"} / mTLS :{d?.local_server.mtls_port ?? 8743} /{" "}
                <a href={webUrlPath} target="_blank" rel="noreferrer">
                  Embedded Dashboard ({webUrlPath}, loopback :{webPort})
                </a>
                )
              </span>
            }
          />
          <KeyValue
            label="aimee-embedded Binary"
            value={
              d?.embedded_binary?.installed
                ? `${d.embedded_binary.version ?? "installed"} (${d.embedded_binary.binary_path})`
                : "not installed (/usr/bin/aimee-embedded)"
            }
            mono
          />
          <KeyValue
            label="Local UDS Authority (Zero HTTPS/mTLS)"
            value={
              d?.embedded_uds?.ready
                ? `Ready (${d.embedded_uds.socket_path}, mode ${d.embedded_uds.mode ?? "0660"})`
                : (d?.embedded_uds?.issues ?? []).join("; ") || "Waiting for aimee-http.sock"
            }
            mono
          />
          <KeyValue
            label="aimee CLI"
            value={d?.cli.installed ? `${d.cli.version ?? "installed"} (${d.cli.binary_path})` : "not installed"}
            mono
          />
          <KeyValue
            label="aimee-embedded-install"
            value={
              d?.embedded_installer?.installed
                ? `installed (${d.embedded_installer.binary_path})`
                : `not installed (${d?.embedded_installer?.binary_path ?? "/usr/bin/aimee-embedded-install"})`
            }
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
            label="aims-db & Native Memory"
            value={
              d?.aims_memory?.native_memory_ready
                ? "Active (aims-db provisioned & native memory online)"
                : d?.aims_memory?.provisioned
                  ? "Provisioned (start local Aimee server to activate)"
                  : d?.aims_memory?.bundle_installed
                    ? "Bundle installed (provisions automatically on start)"
                    : "Memory bundle not installed"
            }
          />
          <KeyValue
            label="Host Web SSO (Trusted Proxy)"
            value={
              d?.trusted_proxy_sso?.configured
                ? `Configured (${d.trusted_proxy_sso.user_header} over loopback)`
                : "Pending first smoothllm-aimee-configure --apply run"
            }
          />
          <KeyValue
            label="mTLS Client Profile (0600, non-symlink)"
            value={d?.mtls_profile.enrolled ? "Verified (0600)" : (d?.mtls_profile.issues ?? []).join("; ") || "Not enrolled"}
          />
          <div className="sg-actions">
            <Button
              size="sm"
              variant="primary"
              disabled={!mutationsEnabled}
              onClick={() => void runServiceAction("start")}
            >
              Start Local Aimee Server
            </Button>
            <Button
              size="sm"
              disabled={!mutationsEnabled}
              onClick={() => setConfirmServiceAction("restart")}
            >
              Restart
            </Button>
            <Button
              size="sm"
              variant="danger"
              disabled={!mutationsEnabled}
              onClick={() => setConfirmServiceAction("stop")}
            >
              Stop
            </Button>
          </div>
        </div>
      </Panel>

      <Panel title="Active Aimee Native Bridges" count={d?.active_bridges.length ?? 0}>
        <DataTable
          columns={bridgeCols}
          rows={d?.active_bridges ?? []}
          rowKey={(b) => b.deployment_id}
          empty={
            <EmptyState
              inline
              message="No active smoothllm-aimee-native@* bridges. Supported deployments enable Aimee Native by default."
            />
          }
        />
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
                onChange={(e) => {
                  setDirty(true);
                  setMode(e.target.value as "local" | "remote");
                }}
              >
                <option value="local">Local Appliance Aimee Server (default)</option>
                <option value="remote">Remote Aimee Server / Shared KB</option>
              </select>
            </Field>
            <Field label="Endpoint Hostname">
              <input
                className="sg-input"
                value={endpointHost}
                onChange={(e) => {
                  setDirty(true);
                  setEndpointHost(e.target.value);
                }}
              />
            </Field>
            <Field label="mTLS Port">
              <input
                className="sg-input"
                type="number"
                value={endpointPort}
                onChange={(e) => {
                  setDirty(true);
                  setEndpointPort(Number(e.target.value) || 8743);
                }}
              />
            </Field>
            {mode === "remote" && (
              <Field label="Single-Use Enrollment Invitation (never persisted)">
                <input
                  className="sg-input"
                  type="password"
                  autoComplete="off"
                  placeholder="Paste single-use invitation from remote Aimee Server"
                  value={invitationToken}
                  onChange={(e) => setInvitationToken(e.target.value)}
                />
              </Field>
            )}
          </div>
          <div className="sg-actions">
            <Button variant="primary" disabled={!mutationsEnabled} onClick={() => void saveEnrollment()}>
              Save Enrollment Metadata
            </Button>
            <Button
              disabled={!mutationsEnabled || (mode === "remote" && !invitationToken.trim())}
              onClick={() => void runEnrollment()}
            >
              {mode === "local" ? "Enroll Local Appliance mTLS" : "Enroll Remote Host via Invitation"}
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

      <ConfirmDialog
        visible={confirmServiceAction !== null}
        title={confirmServiceAction === "stop" ? "Stop Local Aimee Server" : "Restart Local Aimee Server"}
        message={
          confirmServiceAction === "stop"
            ? "Stopping smoothllm-aimee-server.service will cause active smoothllm-aimee-native@* bridges to fail closed (HTTP 503) until authority returns."
            : "Restart smoothllm-aimee-server.service?"
        }
        onCancel={() => setConfirmServiceAction(null)}
        onConfirm={() => {
          const action = confirmServiceAction;
          setConfirmServiceAction(null);
          if (action) {
            void runServiceAction(action);
          }
        }}
      />
    </div>
  );
}
