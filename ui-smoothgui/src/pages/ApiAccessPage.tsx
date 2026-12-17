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
  Switch,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api, ApiTokenItem } from "../api";
import { formatPollStatus, usePolledResource } from "../hooks/usePolledResource";

export function ApiAccessPage({ mutationsEnabled }: { mutationsEnabled: boolean }): React.JSX.Element {
  const toast = useToast();
  const state = usePolledResource(
    async () => {
      const [tokens, routes] = await Promise.all([api.listApiTokens(), api.gatewayRoutes()]);
      return { tokens: tokens.tokens, routes: routes.routes };
    },
    10000
  );

  const [tokenName, setTokenName] = useState("");
  const [createdToken, setCreatedToken] = useState<string | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<ApiTokenItem | null>(null);

  const [testDeploymentId, setTestDeploymentId] = useState("");
  const [useDirect, setUseDirect] = useState(false);
  const [testPrompt, setTestPrompt] = useState("Reply with OK.");
  const [testPersona, setTestPersona] = useState("");
  const [testRole, setTestRole] = useState("");
  const [testProject, setTestProject] = useState("");
  const [testWorkspace, setTestWorkspace] = useState("");
  const [testCwd, setTestCwd] = useState("");
  const [testResult, setTestResult] = useState<Record<string, unknown> | null>(null);

  const createToken = async (): Promise<void> => {
    try {
      const res = await api.createApiToken(tokenName);
      setCreatedToken(res.token);
      setTokenName("");
      toast.success(`Created API token "${res.name}"`);
      await state.refresh();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const runEndpointTest = async (): Promise<void> => {
    try {
      const res = await api.testGatewayEndpoint({
        deployment_id: testDeploymentId,
        use_direct: useDirect,
        prompt: testPrompt,
        persona: testPersona || undefined,
        role: testRole || undefined,
        project: testProject || undefined,
        workspace: testWorkspace || undefined,
        cwd: testCwd || undefined,
      });
      setTestResult(res);
      if (res.fail_closed_503) {
        toast.error("Aimee Native bridge failed closed (HTTP 503): verify Aimee Server authority");
      } else if (res.ok) {
        toast.success(`Endpoint responded HTTP ${String(res.status_code)} in ${String(res.latency_ms)} ms`);
      } else {
        toast.error(`Endpoint probe returned HTTP ${String(res.status_code ?? 0)}`);
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const tokenCols: Column<ApiTokenItem>[] = [
    { key: "name", label: "Name" },
    { key: "actor", label: "Actor" },
    { key: "created_at", label: "Created" },
    {
      key: "active",
      label: "Status",
      render: (t) => <Badge label={t.active ? "active" : "revoked"} variant={t.active ? "success" : "neutral"} />,
    },
    {
      key: "actions",
      label: "Actions",
      render: (t) => (
        <Button
          size="sm"
          variant="danger"
          disabled={!mutationsEnabled || !t.active}
          onClick={() => setRevokeTarget(t)}
        >
          Revoke
        </Button>
      ),
    },
  ];

  const routeCols: Column<Record<string, unknown>>[] = [
    { key: "alias", label: "Alias" },
    { key: "engine", label: "Engine" },
    {
      key: "gateway_endpoint",
      label: "Gateway Alias URL",
      render: (r) => <span className="sg-mono">{String(r.gateway_endpoint ?? "/v1")}</span>,
    },
    {
      key: "managed_endpoint",
      label: "Upstream Bridge / Engine",
      render: (r) => <span className="sg-mono">{String(r.managed_endpoint ?? "")}</span>,
    },
    {
      key: "direct_endpoint",
      label: "Direct Loopback Endpoint",
      render: (r) => <span className="sg-mono">{String(r.direct_endpoint ?? "")}</span>,
    },
    {
      key: "aimee_native_enabled",
      label: "Routing",
      render: (r) => (
        <Badge
          label={r.aimee_native_enabled ? "via aimee-native bridge" : "direct engine"}
          variant={r.aimee_native_enabled ? "success" : "neutral"}
        />
      ),
    },
  ];

  return (
    <div className="sg-page">
      <PageHeader title="API Access & Managed Endpoints" status={formatPollStatus(state)} />

      <Panel title="Managed Inference Routes" count={state.data?.routes.length ?? 0}>
        <DataTable
          columns={routeCols}
          rows={state.data?.routes ?? []}
          rowKey={(r) => String(r.deployment_id ?? r.alias)}
          empty={<EmptyState inline message="No inference routes. Create a deployment to expose an OpenAI-compatible endpoint." />}
        />
      </Panel>

      <Panel title="Test Managed or Direct Inference Endpoint (Loopback Probe)">
        <div className="sg-stack">
          <div className="sg-form-grid">
            <Field label="Target Deployment">
              <select
                className="sg-select"
                value={testDeploymentId}
                onChange={(e) => setTestDeploymentId(e.target.value)}
              >
                <option value="">Select deployment...</option>
                {(state.data?.routes ?? []).map((r) => (
                  <option key={String(r.deployment_id)} value={String(r.deployment_id)}>
                    {String(r.alias)} ({String(r.engine)})
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Test Prompt">
              <input className="sg-input" value={testPrompt} onChange={(e) => setTestPrompt(e.target.value)} />
            </Field>
            <Field label="X-Aimee-Persona (optional)">
              <input
                className="sg-input"
                placeholder="engineer"
                value={testPersona}
                onChange={(e) => setTestPersona(e.target.value)}
              />
            </Field>
            <Field label="X-Aimee-Role (optional)">
              <input
                className="sg-input"
                placeholder="operator"
                value={testRole}
                onChange={(e) => setTestRole(e.target.value)}
              />
            </Field>
          </div>
          <Disclosure summary="Aimee project / workspace / cwd context headers (optional)">
            <div className="sg-form-grid">
              <Field label="X-Aimee-Project">
                <input
                  className="sg-input"
                  placeholder="smoothllm"
                  value={testProject}
                  onChange={(e) => setTestProject(e.target.value)}
                />
              </Field>
              <Field label="X-Aimee-Workspace">
                <input
                  className="sg-input"
                  placeholder="main"
                  value={testWorkspace}
                  onChange={(e) => setTestWorkspace(e.target.value)}
                />
              </Field>
              <Field label="X-Aimee-Cwd">
                <input
                  className="sg-input"
                  placeholder="/var/lib/smoothllm"
                  value={testCwd}
                  onChange={(e) => setTestCwd(e.target.value)}
                />
              </Field>
            </div>
          </Disclosure>
          <Switch
            checked={useDirect}
            label="Bypass aimee-native bridge and probe direct engine loopback port"
            onChange={setUseDirect}
          />
          <div className="sg-actions">
            <Button variant="primary" disabled={!testDeploymentId} onClick={() => void runEndpointTest()}>
              Send Test Request
            </Button>
          </div>
          {testResult && (
            <div className="sg-stack">
              <div className={`sg-banner ${testResult.ok ? "" : "error"}`}>
                <KeyValue
                  label="Probe Outcome"
                  value={`HTTP ${String(testResult.status_code ?? 0)} · ${String(testResult.latency_ms ?? 0)} ms · ${String(testResult.target_url ?? "")}`}
                  mono
                />
              </div>
              <Disclosure summary="Response preview (redacted)" defaultOpen>
                <pre className="sg-log-pre">{String(testResult.response_preview ?? "(empty)")}</pre>
              </Disclosure>
            </div>
          )}
        </div>
      </Panel>

      <Panel title="Automation & CLI API Tokens (Bearer)">
        <div className="sg-stack">
          <div className="sg-actions">
            <Field label="New Token Name">
              <input
                className="sg-input"
                placeholder="ci-automation"
                value={tokenName}
                onChange={(e) => setTokenName(e.target.value)}
              />
            </Field>
            <Button
              variant="primary"
              disabled={!mutationsEnabled || !tokenName.trim()}
              onClick={() => void createToken()}
            >
              Generate Token
            </Button>
          </div>
          {createdToken && (
            <div className="sg-banner warn">
              Copy this token now (shown once; only its SHA-256 hash is stored):{" "}
              <strong className="sg-mono">{createdToken}</strong>
            </div>
          )}
          <DataTable
            columns={tokenCols}
            rows={state.data?.tokens ?? []}
            rowKey={(t) => t.id}
            empty={<EmptyState inline message="No named API tokens. Generate a revocable Bearer token for CLI/automation." />}
          />
        </div>
      </Panel>

      <ConfirmDialog
        visible={revokeTarget !== null}
        title="Revoke API Token"
        message={`Revoke Bearer token "${revokeTarget?.name ?? ""}" immediately?`}
        confirmText="Revoke"
        onCancel={() => setRevokeTarget(null)}
        onConfirm={() => {
          const target = revokeTarget;
          setRevokeTarget(null);
          if (!target) return;
          void api
            .revokeApiToken(target.id)
            .then(() => {
              toast.success(`Revoked token ${target.name}`);
              return state.refresh();
            })
            .catch((err) => toast.error(err instanceof Error ? err.message : String(err)));
        }}
      />
    </div>
  );
}
