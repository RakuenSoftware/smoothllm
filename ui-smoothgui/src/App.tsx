import { useCallback, useEffect, useMemo, useState } from "react";
import {
  GateOrVerifyResponse,
  HealthResponse,
  ProfileSummary,
  SmoothLLMApiClient,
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
      const [h, d, t, a, pw, tu, rb, rbPlan, prof] = await Promise.all([
        client.health(),
        client.diagnostics(),
        client.topology(),
        client.aptStatus(),
        client.powerStatus(),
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
