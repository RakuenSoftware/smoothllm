import React from "react";
import { Badge, Button, KeyValue, PageHeader, Panel, StatusDot } from "@rakuensoftware/smoothgui";
import { api } from "../api";
import { ResourceMeter } from "../components/ResourceMeter";
import { usePolledResource } from "../hooks/usePolledResource";

export function DashboardPage(): React.JSX.Element {
  const state = usePolledResource(
    async () => {
      const [health, inv, deps, res, profiles, aimee] = await Promise.all([
        api.health(),
        api.inventory(),
        api.deployments(),
        api.schedulingResources(),
        api.profiles(),
        api.aimeeStatus(),
      ]);
      return { health, inv, deps, res, profiles, aimee };
    },
    5000
  );

  const d = state.data;
  const activeDeps = d?.deps.deployments.filter((x) => x.runtime?.readiness === "ready").length ?? 0;

  return (
    <div className="sg-page">
      <PageHeader
        title="Dashboard"
        actions={
          <Button size="sm" onClick={() => void state.refresh()}>
            Refresh
          </Button>
        }
        status={
          state.stale
            ? `Stale sample (${state.error ?? "retrying"})`
            : state.lastUpdated
              ? `Updated ${state.lastUpdated.toLocaleTimeString()}`
              : "Loading host telemetry..."
        }
      />

      <div className="sg-cards">
        <div className="sg-card">
          <div className="sg-card-label">Admin Service</div>
          <div className="sg-card-value">
            <StatusDot status={d?.health.status === "ok" ? "ok" : "warn"} label={d?.health.version ?? "—"} />
          </div>
        </div>
        <div className="sg-card">
          <div className="sg-card-label">Active Deployments</div>
          <div className="sg-card-value">
            {activeDeps} / {d?.deps.deployments.length ?? 0}
          </div>
        </div>
        <div className="sg-card">
          <div className="sg-card-label">Active TuneD Profile</div>
          <div className="sg-card-value">{d?.profiles.active_profile ?? "none"}</div>
        </div>
        <div className="sg-card">
          <div className="sg-card-label">Aimee Native Authority</div>
          <div className="sg-card-value">
            <Badge
              label={d?.aimee.mtls_profile.enrolled ? "mTLS enrolled" : "unenrolled (fail-closed 503)"}
              variant={d?.aimee.mtls_profile.enrolled ? "success" : "warning"}
            />
          </div>
        </div>
      </div>

      <Panel title="Per-Device VRAM & Reservations" count={d?.res.devices.length ?? 0}>
        <div className="sg-stack">
          {(d?.res.devices ?? []).map((dev) => (
            <ResourceMeter
              key={dev.device_id}
              label={`${dev.device_id} (${dev.vendor}${dev.arch ? ` · ${dev.arch}` : ""})`}
              totalBytes={dev.total_vram_bytes}
              usedBytes={dev.used_vram_bytes}
              reservedBytes={dev.reserved_vram_bytes ?? 0}
            />
          ))}
          {d?.inv.total_ram_bytes && (
            <ResourceMeter
              label="Host RAM"
              totalBytes={d.inv.total_ram_bytes}
              usedBytes={
                d.inv.available_ram_bytes !== null
                  ? d.inv.total_ram_bytes - d.inv.available_ram_bytes
                  : null
              }
            />
          )}
        </div>
      </Panel>

      <Panel title="Control Plane Summary">
        <div className="sg-stack">
          <KeyValue
            label="Mutations"
            value={d?.health.mutations_enabled ? "Enabled" : "Read-only (--allow-mutations off)"}
          />
          <KeyValue
            label="Aimee Local Server"
            value={d?.aimee.local_server.active ? "Active (:8743 mTLS / :8443 Web)" : d?.aimee.local_server.active_state ?? "unknown"}
          />
          <KeyValue
            label="Active Aimee Native Bridges"
            value={String(d?.aimee.active_bridges.length ?? 0)}
          />
        </div>
      </Panel>
    </div>
  );
}
