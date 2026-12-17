import React, { useState } from "react";
import {
  Badge,
  Button,
  ConfirmDialog,
  DataTable,
  EmptyState,
  Field,
  PageHeader,
  Panel,
  useToast,
} from "@rakuensoftware/smoothgui";
import type { Column } from "@rakuensoftware/smoothgui";
import { api, ApiTokenItem } from "../api";
import { usePolledResource } from "../hooks/usePolledResource";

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
      key: "managed_endpoint",
      label: "Managed OpenAI Endpoint",
      render: (r) => <span className="sg-mono">{String(r.managed_endpoint ?? "")}</span>,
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
      <PageHeader title="API Access & Managed Endpoints" />

      <Panel title="Managed Inference Routes" count={state.data?.routes.length ?? 0}>
        <DataTable
          columns={routeCols}
          rows={state.data?.routes ?? []}
          rowKey={(r) => String(r.deployment_id ?? r.alias)}
          empty={<EmptyState title="No inference routes" description="Create a deployment to expose an OpenAI-compatible endpoint." />}
        />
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
            empty={<EmptyState title="No named API tokens" description="Generate a revocable Bearer token for CLI/automation." />}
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
