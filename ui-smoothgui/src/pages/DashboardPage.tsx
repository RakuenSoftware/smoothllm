import React from "react";
import { Link } from "react-router-dom";
import { Badge, Button, KeyValue, PageHeader, Panel, StatusDot } from "@rakuensoftware/smoothgui";
import { api } from "../api";
import { ResourceMeter } from "../components/ResourceMeter";
import { formatPollStatus, usePolledResource } from "../hooks/usePolledResource";

export function DashboardPage(): React.JSX.Element {
  const state = usePolledResource(
    async () => {
      const [healthRes, invRes, depsRes, resRes, profilesRes, aimeeRes] = await Promise.allSettled([
        api.health(),
        api.inventory(),
        api.deployments(),
        api.schedulingResources(),
        api.profiles(),
        api.aimeeStatus(),
      ]);
      const errors: string[] = [];
      if (healthRes.status === "rejected") errors.push(`health: ${String(healthRes.reason)}`);
      if (invRes.status === "rejected") errors.push(`inventory: ${String(invRes.reason)}`);
      if (depsRes.status === "rejected") errors.push(`deployments: ${String(depsRes.reason)}`);
      if (resRes.status === "rejected") errors.push(`scheduling: ${String(resRes.reason)}`);
      if (profilesRes.status === "rejected") errors.push(`profiles: ${String(profilesRes.reason)}`);
      if (aimeeRes.status === "rejected") errors.push(`aimee: ${String(aimeeRes.reason)}`);
      return {
        health: healthRes.status === "fulfilled" ? healthRes.value : null,
        inv: invRes.status === "fulfilled" ? invRes.value : null,
        deps: depsRes.status === "fulfilled" ? depsRes.value : null,
        res: resRes.status === "fulfilled" ? resRes.value : null,
        profiles: profilesRes.status === "fulfilled" ? profilesRes.value : null,
        aimee: aimeeRes.status === "fulfilled" ? aimeeRes.value : null,
        errors,
      };
    },
    5000
  );

  const d = state.data;
  const deployments = d?.deps?.deployments ?? [];
  const activeDeps = deployments.filter((x) => x.runtime?.readiness === "ready").length;
  const queuedDeps = deployments.filter((x) => x.runtime?.readiness === "queued").length;
  const failedDeps = deployments.filter((x) => x.runtime?.readiness === "failed").length;
  const sleepInhibited = Boolean(d?.res?.sleep_inhibition?.inhibited);

  return (
    <div className="sg-page">
      <PageHeader
        title="Dashboard"
        actions={
          <Button size="sm" onClick={() => void state.refresh()}>
            Refresh
          </Button>
        }
        status={formatPollStatus(state)}
      />

      {d?.errors && d.errors.length > 0 && (
        <div className="sg-banner warn">
          Partial subsystem telemetry unavailable ({d.errors.length}): {d.errors.join(" · ")}{" "}
          <Link to="/system/diagnostics">Inspect Diagnostics</Link>
        </div>
      )}

      {d?.aimee && !d.aimee.mtls_profile.enrolled && (
        <div className="sg-banner warn">
          Aimee Native mTLS profile is not enrolled (bridges fail closed with HTTP 503).{" "}
          <Link to="/aimee">Configure Aimee Enrollment</Link>
        </div>
      )}

      {(failedDeps > 0 || queuedDeps > 0 || sleepInhibited) && (
        <div className="sg-banner">
          {failedDeps > 0 && (
            <>
              <strong>{failedDeps} failed deployment(s)</strong> — <Link to="/deployments">Resolve in Deployments</Link>
              {" · "}
            </>
          )}
          {queuedDeps > 0 && (
            <>
              <strong>{queuedDeps} queued deployment(s)</strong> — <Link to="/scheduling">Manage Queue</Link>
              {" · "}
            </>
          )}
          {sleepInhibited && (
            <>
              Auto-sleep currently inhibited — <Link to="/scheduling">View Sleep Inhibition</Link>
            </>
          )}
        </div>
      )}

      <div className="sg-cards">
        <div className="sg-card">
          <div className="sg-card-label">Admin Service</div>
          <div className="sg-card-value">
            <StatusDot status={d?.health?.status === "ok" ? "ok" : "warn"} label={d?.health?.version ?? "—"} />
          </div>
        </div>
        <div className="sg-card">
          <div className="sg-card-label">Active / Queued Deployments</div>
          <div className="sg-card-value">
            {activeDeps} / {deployments.length}
            {queuedDeps > 0 ? ` (${queuedDeps} queued)` : ""}
          </div>
        </div>
        <div className="sg-card">
          <div className="sg-card-label">Active TuneD Profile</div>
          <div className="sg-card-value">{d?.profiles?.active_profile ?? "none"}</div>
        </div>
        <div className="sg-card">
          <div className="sg-card-label">Aimee Native Authority</div>
          <div className="sg-card-value">
            <Badge
              label={d?.aimee?.mtls_profile.enrolled ? "mTLS enrolled" : "unenrolled (fail-closed 503)"}
              variant={d?.aimee?.mtls_profile.enrolled ? "success" : "warning"}
            />
          </div>
        </div>
      </div>

      <Panel title="Per-Device VRAM & Reservations" count={d?.res?.devices.length ?? 0}>
        <div className="sg-stack">
          {(d?.res?.devices ?? []).map((dev) => (
            <ResourceMeter
              key={dev.device_id}
              label={`${dev.device_id} (${dev.vendor}${dev.arch ? ` · ${dev.arch}` : ""})`}
              totalBytes={dev.total_vram_bytes}
              usedBytes={dev.used_vram_bytes}
              reservedBytes={dev.reserved_vram_bytes ?? 0}
            />
          ))}
          {d?.inv?.total_ram_bytes && (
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
            value={d?.health?.mutations_enabled ? "Enabled" : "Read-only (--allow-mutations off)"}
          />
          <KeyValue
            label="Aimee Local Server"
            value={d?.aimee?.local_server.active ? "Active (:8743 mTLS / /aimee-app)" : d?.aimee?.local_server.active_state ?? "unknown"}
          />
          <KeyValue
            label="Active Aimee Native Bridges"
            value={String(d?.aimee?.active_bridges.length ?? 0)}
          />
          <div className="sg-actions">
            <Link to="/models">Model Library</Link>
            <Link to="/deployments">Deployments</Link>
            <Link to="/scheduling">Scheduling &amp; Resources</Link>
            <Link to="/benchmarks">Benchmarks</Link>
            <Link to="/system/diagnostics">Diagnostics &amp; Recovery</Link>
          </div>
        </div>
      </Panel>
    </div>
  );
}
