import { useCallback, useEffect, useMemo, useState } from "react";
import {
  GateOrVerifyResponse,
  HealthResponse,
  ProfileSummary,
  SmoothLLMApiClient,
  StorageSummaryResponse,
  TupleSummary
} from "./api";

export function App() {
  const [token, setToken] = useState<string>(() => sessionStorage.getItem("smoothllm_admin_token") ?? "");
  const [error, setError] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [diagnostics, setDiagnostics] = useState<Record<string, unknown> | null>(null);
  const [topology, setTopology] = useState<Record<string, unknown> | null>(null);
  const [aptStatus, setAptStatus] = useState<Record<string, unknown> | null>(null);
  const [powerStatus, setPowerStatus] = useState<Record<string, unknown> | null>(null);
  const [storage, setStorage] = useState<StorageSummaryResponse | null>(null);
  const [modelFilter, setModelFilter] = useState<string>("");
  const [cleanupFeedback, setCleanupFeedback] = useState<string | null>(null);
  const [tuples, setTuples] = useState<TupleSummary[]>([]);
  const [tupleResult, setTupleResult] = useState<GateOrVerifyResponse | null>(null);
  const [rollback, setRollback] = useState<Record<string, unknown> | null>(null);
  const [profiles, setProfiles] = useState<ProfileSummary[]>([]);
  const [activeProfile, setActiveProfile] = useState<string | null>(null);

  const client = useMemo(() => new SmoothLLMApiClient(() => token), [token]);

  const refresh = useCallback(async () => {
    setError(null);
    try {
      if (token.trim()) {
        sessionStorage.setItem("smoothllm_admin_token", token.trim());
      }
      const [h, d, t, a, pw, st, tu, rb, rbPlan, prof] = await Promise.all([
        client.health(),
        client.diagnostics(),
        client.topology(),
        client.aptStatus(),
        client.powerStatus(),
        client.storage(),
        client.tuples(),
        client.rollback(),
        client.rollbackPlan(),
        client.profiles()
      ]);
      setHealth(h);
      setDiagnostics(d);
      setTopology(t);
      setAptStatus(a);
      setPowerStatus(pw);
      setStorage(st);
      setTuples(tu.tuples);
      setRollback({ status: rb, plan: rbPlan });
      setProfiles(prof.profiles);
      setActiveProfile(prof.active_profile);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client, token]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return (
    <div style={{ fontFamily: "system-ui, sans-serif", padding: "1.5rem", maxWidth: 1200, margin: "0 auto" }}>
      <header style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "1rem" }}>
        <div>
          <h1 style={{ margin: 0 }}>SmoothLLM Admin</h1>
          <small>
            {health ? `v${health.version} (mutations: ${health.mutations_enabled ? "enabled" : "read-only"})` : "Connecting..."}
          </small>
        </div>
        <div style={{ display: "flex", gap: "0.5rem" }}>
          <input
            type="password"
            placeholder="Bearer token (optional)"
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
          <button type="button" onClick={() => void refresh()}>
            Refresh
          </button>
        </div>
      </header>

      {error && (
        <div role="alert" style={{ padding: "0.75rem", background: "#3b1d1d", color: "#ffd6d6", marginBottom: "1rem" }}>
          {error}
        </div>
      )}

      {storage && (
        <section style={{ marginBottom: "1.5rem" }}>
          <h2>Models &amp; Inference Engine Cleanup</h2>
          <p style={{ opacity: 0.8 }}>
            Models: <strong>{storage.summary.models_human}</strong> ({storage.summary.model_count}) | Junk:{" "}
            <strong>{storage.summary.prunable_model_junk_human}</strong> | Engine Caches:{" "}
            <strong>{storage.summary.engine_artifacts_human}</strong> ({storage.summary.engine_artifact_count})
          </p>
          {cleanupFeedback && <p style={{ color: "#3fb950" }}>{cleanupFeedback}</p>}
          <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", marginBottom: "0.75rem" }}>
            <input
              type="search"
              placeholder="Filter models..."
              value={modelFilter}
              onChange={(e) => setModelFilter(e.target.value)}
            />
            <button
              type="button"
              disabled={!health?.mutations_enabled || storage.models.prunable_count === 0}
              onClick={async () => {
                try {
                  const preview = await client.cleanStorage({ action: "prune", dry_run: true });
                  if (window.confirm(`Prune incomplete/orphaned files and free ${String(preview.freed_human)}?`)) {
                    const res = await client.cleanStorage({ action: "prune", dry_run: false });
                    setCleanupFeedback(`Pruned junk — freed ${String(res.freed_human)}.`);
                    await refresh();
                  }
                } catch (e) {
                  setError(String(e));
                }
              }}
            >
              Prune Junk ({storage.summary.prunable_model_junk_human})
            </button>
            <button
              type="button"
              disabled={!health?.mutations_enabled || storage.summary.engine_artifact_count === 0}
              onClick={async () => {
                try {
                  const preview = await client.cleanStorage({ action: "clean_engines", engines: ["all"], dry_run: true });
                  if (window.confirm(`Clean idle engine caches and free ${String(preview.freed_human)}?`)) {
                    const res = await client.cleanStorage({ action: "clean_engines", engines: ["all"], dry_run: false });
                    setCleanupFeedback(`Cleaned engine caches — freed ${String(res.freed_human)}.`);
                    await refresh();
                  }
                } catch (e) {
                  setError(String(e));
                }
              }}
            >
              Clean Idle Engine Caches ({storage.summary.engine_artifacts_human})
            </button>
          </div>
          <table style={{ width: "100%", borderCollapse: "collapse", marginBottom: "1rem" }}>
            <thead>
              <tr>
                <th align="left">Model</th>
                <th align="left">Source</th>
                <th align="right">Size</th>
                <th align="right">Action</th>
              </tr>
            </thead>
            <tbody>
              {storage.models.models
                .filter((m) => !modelFilter.trim() || m.name.toLowerCase().includes(modelFilter.toLowerCase()))
                .map((m) => (
                  <tr key={m.id}>
                    <td>{m.name}</td>
                    <td>{m.source}</td>
                    <td align="right">{m.size_human}</td>
                    <td align="right">
                      <button
                        type="button"
                        disabled={!health?.mutations_enabled}
                        onClick={async () => {
                          try {
                            const preview = await client.cleanStorage({ action: "remove_model", query: m.id, dry_run: true });
                            if (window.confirm(`Delete ${m.name} and free ${String(preview.freed_human)}?`)) {
                              const res = await client.cleanStorage({ action: "remove_model", query: m.id, dry_run: false });
                              setCleanupFeedback(`Deleted ${m.name} — freed ${String(res.freed_human)}.`);
                              await refresh();
                            }
                          } catch (e) {
                            setError(String(e));
                          }
                        }}
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </section>
      )}

      <section style={{ marginBottom: "1.25rem" }}>
        <h2>Qualification Tuples</h2>
        <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem", marginBottom: "0.75rem" }}>
          {tuples.map((t) => (
            <span key={t.tuple_id} style={{ display: "inline-flex", gap: "0.25rem" }}>
              <button type="button" onClick={() => void client.verifyTuple(t.tuple_id).then(setTupleResult).catch((e) => setError(String(e)))}>
                Verify {t.tuple_id}
              </button>
              <button type="button" onClick={() => void client.gateTuple(t.tuple_id).then(setTupleResult).catch((e) => setError(String(e)))}>
                Gate {t.tuple_id}
              </button>
            </span>
          ))}
        </div>
        {tupleResult && <pre>{JSON.stringify(tupleResult, null, 2)}</pre>}
      </section>

      <section style={{ marginBottom: "1.25rem" }}>
        <h2>TuneD Profiles (Active: {activeProfile ?? "none"})</h2>
        <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
          {profiles.map((p) => (
            <button
              key={p.name}
              type="button"
              disabled={!health?.mutations_enabled}
              onClick={() => void client.selectProfile(p.name).then(() => refresh()).catch((e) => setError(String(e)))}
            >
              {p.name}
            </button>
          ))}
        </div>
      </section>

      <section style={{ marginBottom: "1.25rem" }}>
        <h2>Power &amp; Wake-on-LAN</h2>
        <button
          type="button"
          disabled={!health?.mutations_enabled}
          onClick={() => void client.enableWol().then(() => refresh()).catch((e) => setError(String(e)))}
        >
          Arm Wake-on-LAN
        </button>
      </section>

      <section style={{ marginBottom: "1.25rem" }}>
        <h2>Diagnostics, Topology, Power/WoL, APT &amp; Rollback</h2>
        <pre>{JSON.stringify({ diagnostics, topology, powerStatus, aptStatus, rollback }, null, 2)}</pre>
      </section>
    </div>
  );
}
