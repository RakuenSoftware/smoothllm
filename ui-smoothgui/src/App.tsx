import { useCallback, useEffect, useMemo, useState } from "react";
import {
  GateOrVerifyResponse,
  HealthResponse,
  NetworkStatusResponse,
  ProfileSummary,
  RadianceStatusResponse,
  SmoothLLMApiClient,
  TupleSummary
} from "./api";

export function App() {
  const [token, setToken] = useState<string>(() => sessionStorage.getItem("smoothllm_admin_token") ?? "");
  const [error, setError] = useState<string | null>(null);
  const [actionOutput, setActionOutput] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [diagnostics, setDiagnostics] = useState<Record<string, unknown> | null>(null);
  const [topology, setTopology] = useState<Record<string, unknown> | null>(null);
  const [aptStatus, setAptStatus] = useState<Record<string, unknown> | null>(null);
  const [network, setNetwork] = useState<NetworkStatusResponse | null>(null);
  const [radiance, setRadiance] = useState<RadianceStatusResponse | null>(null);
  const [powerStatus, setPowerStatus] = useState<Record<string, unknown> | null>(null);
  const [tuples, setTuples] = useState<TupleSummary[]>([]);
  const [tupleResult, setTupleResult] = useState<GateOrVerifyResponse | null>(null);
  const [rollback, setRollback] = useState<Record<string, unknown> | null>(null);
  const [profiles, setProfiles] = useState<ProfileSummary[]>([]);
  const [activeProfile, setActiveProfile] = useState<string | null>(null);

  // Network form state
  const [netIface, setNetIface] = useState("");
  const [netMode, setNetMode] = useState<"static" | "dhcp">("static");
  const [netAddr, setNetAddr] = useState("");
  const [netGw, setNetGw] = useState("");
  const [netDns, setNetDns] = useState("");
  const [netMetric, setNetMetric] = useState("100");

  // Radiance form state
  const [radKvDtype, setRadKvDtype] = useState("i8");
  const [radSlots, setRadSlots] = useState("8");
  const [radMaxLen, setRadMaxLen] = useState("131072");
  const [radTp, setRadTp] = useState("2");
  const [radRestart, setRadRestart] = useState(true);
  const [radRawYaml, setRadRawYaml] = useState("");

  // Power policy form state
  const [idleTimeoutMin, setIdleTimeoutMin] = useState("15");
  const [pollInterval, setPollInterval] = useState("30");
  const [maxLoad, setMaxLoad] = useState("0.2");
  const [maxGpuBusy, setMaxGpuBusy] = useState("5");
  const [watchedPorts, setWatchedPorts] = useState("22, 8000, 8080, 11434");
  const [stopServices, setStopServices] = useState("radiance.service");
  const [ignoreVram, setIgnoreVram] = useState(true);
  const [requireWol, setRequireWol] = useState(true);

  const client = useMemo(() => new SmoothLLMApiClient(() => token), [token]);

  const refresh = useCallback(async () => {
    setError(null);
    try {
      if (token.trim()) {
        sessionStorage.setItem("smoothllm_admin_token", token.trim());
      }
      const [h, d, t, a, net, rad, pw, tu, rb, rbPlan, prof] = await Promise.all([
        client.health(),
        client.diagnostics(),
        client.topology(),
        client.aptStatus(),
        client.network(),
        client.radiance(),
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
      setNetwork(net);
      setRadiance(rad);
      setPowerStatus(pw);
      setTuples(tu.tuples);
      setRollback({ status: rb, plan: rbPlan });
      setProfiles(prof.profiles);
      setActiveProfile(prof.active_profile);

      if (net.interfaces.length > 0) {
        const current = net.interfaces.find((n) => n.interface === netIface) ?? net.interfaces[0];
        setNetIface(current.interface);
        setNetMode(current.mode);
        setNetAddr(current.static_config?.address ?? current.addresses.find((x) => x.family === "inet")?.address ?? "");
        setNetGw(current.static_config?.gateway ?? current.gateway ?? "");
        setNetDns((current.static_config?.dns ?? []).join(", "));
        setNetMetric(String(current.static_config?.metric ?? current.metric ?? 100));
      }

      const rc = rad.config ?? {};
      if (rc["kv-cache-dtype"]) setRadKvDtype(String(rc["kv-cache-dtype"]));
      if (rc["max-num-seqs"] !== undefined) setRadSlots(String(rc["max-num-seqs"]));
      if (rc["max-model-len"] !== undefined) setRadMaxLen(String(rc["max-model-len"]));
      if (rc.tp !== undefined) setRadTp(String(rc.tp));
      setRadRawYaml(rad.raw_yaml ?? "");

      const pc = (pw.config ?? {}) as Record<string, unknown>;
      if (pc.idle_timeout_s !== undefined) {
        setIdleTimeoutMin(String(Math.max(1, Math.round(Number(pc.idle_timeout_s) / 60))));
      }
      if (pc.poll_interval_s !== undefined) setPollInterval(String(pc.poll_interval_s));
      if (pc.max_load_per_core !== undefined) setMaxLoad(String(pc.max_load_per_core));
      if (pc.max_gpu_busy_percent !== undefined) setMaxGpuBusy(String(pc.max_gpu_busy_percent));
      if (Array.isArray(pc.watched_tcp_ports)) setWatchedPorts(pc.watched_tcp_ports.join(", "));
      if (Array.isArray(pc.stop_services_before_sleep)) setStopServices(pc.stop_services_before_sleep.join(", "));
      if (typeof pc.ignore_vram_residency === "boolean") setIgnoreVram(pc.ignore_vram_residency);
      if (typeof pc.require_wol_armed === "boolean") setRequireWol(pc.require_wol_armed);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [client, token, netIface]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const mutationsEnabled = Boolean(health?.mutations_enabled);
  const sleepDaemon = (powerStatus?.sleep_daemon ?? {}) as { enabled?: boolean; active_state?: string };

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

      {actionOutput && (
        <pre style={{ padding: "0.75rem", background: "#142230", color: "#cde7ff", marginBottom: "1rem", overflow: "auto" }}>
          {actionOutput}
        </pre>
      )}

      <section style={{ marginBottom: "1.25rem" }}>
        <h2>Network (Static / DHCP)</h2>
        <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", marginBottom: "0.5rem" }}>
          <select value={netIface} onChange={(e) => setNetIface(e.target.value)}>
            {(network?.interfaces ?? []).map((n) => (
              <option key={n.interface} value={n.interface}>
                {n.interface} ({n.mode}, {n.mac})
              </option>
            ))}
          </select>
          <select value={netMode} onChange={(e) => setNetMode(e.target.value as "static" | "dhcp")}>
            <option value="static">static</option>
            <option value="dhcp">dhcp</option>
          </select>
          <input placeholder="Address CIDR" value={netAddr} onChange={(e) => setNetAddr(e.target.value)} />
          <input placeholder="Gateway" value={netGw} onChange={(e) => setNetGw(e.target.value)} />
          <input placeholder="DNS" value={netDns} onChange={(e) => setNetDns(e.target.value)} />
          <input placeholder="Metric" type="number" value={netMetric} onChange={(e) => setNetMetric(e.target.value)} />
          <button
            type="button"
            disabled={!mutationsEnabled || !netIface}
            onClick={() =>
              void client
                .configureNetwork({
                  interface: netIface,
                  mode: netMode,
                  ...(netMode === "static"
                    ? {
                        address: netAddr,
                        ...(netGw ? { gateway: netGw } : {}),
                        ...(netDns ? { dns: netDns } : {}),
                        ...(netMetric ? { metric: Number(netMetric) } : {})
                      }
                    : {})
                })
                .then((r) => {
                  setActionOutput(JSON.stringify(r, null, 2));
                  return refresh();
                })
                .catch((e) => setError(String(e)))
            }
          >
            Apply Network
          </button>
        </div>
      </section>

      <section style={{ marginBottom: "1.25rem" }}>
        <h2>Radiance ({radiance?.service.active_state ?? "unknown"})</h2>
        <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", marginBottom: "0.5rem" }}>
          {(["start", "restart", "stop"] as const).map((act) => (
            <button
              key={act}
              type="button"
              disabled={!mutationsEnabled}
              onClick={() =>
                void client
                  .controlRadianceService(act)
                  .then((r) => {
                    setActionOutput(JSON.stringify(r, null, 2));
                    return refresh();
                  })
                  .catch((e) => setError(String(e)))
              }
            >
              {act}
            </button>
          ))}
        </div>
        <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", marginBottom: "0.5rem" }}>
          <select value={radKvDtype} onChange={(e) => setRadKvDtype(e.target.value)}>
            {["i8", "bf16", "f16", "fp8", "q8_0", "f32"].map((dt) => (
              <option key={dt} value={dt}>
                {dt}
              </option>
            ))}
          </select>
          <input type="number" value={radSlots} onChange={(e) => setRadSlots(e.target.value)} placeholder="max-num-seqs" />
          <input type="number" value={radMaxLen} onChange={(e) => setRadMaxLen(e.target.value)} placeholder="max-model-len" />
          <input type="number" value={radTp} onChange={(e) => setRadTp(e.target.value)} placeholder="tp" />
          <label>
            <input type="checkbox" checked={radRestart} onChange={(e) => setRadRestart(e.target.checked)} /> Restart
          </label>
          <button
            type="button"
            disabled={!mutationsEnabled}
            onClick={() =>
              void client
                .configureRadiance({
                  kv_cache_dtype: radKvDtype,
                  max_num_seqs: Number(radSlots),
                  max_model_len: Number(radMaxLen),
                  tp: Number(radTp),
                  restart: radRestart
                })
                .then((r) => {
                  setActionOutput(JSON.stringify(r, null, 2));
                  return refresh();
                })
                .catch((e) => setError(String(e)))
            }
          >
            Save Radiance Config
          </button>
        </div>
        <textarea
          rows={5}
          style={{ width: "100%", fontFamily: "monospace" }}
          value={radRawYaml}
          onChange={(e) => setRadRawYaml(e.target.value)}
        />
        <button
          type="button"
          disabled={!mutationsEnabled}
          onClick={() =>
            void client
              .configureRadiance({ raw_yaml: radRawYaml, restart: radRestart })
              .then((r) => {
                setActionOutput(JSON.stringify(r, null, 2));
                return refresh();
              })
              .catch((e) => setError(String(e)))
          }
        >
          Save Raw YAML
        </button>
      </section>

      <section style={{ marginBottom: "1.25rem" }}>
        <h2>Power, Wake-on-LAN &amp; Idle Auto-Sleep ({sleepDaemon.active_state ?? "unknown"})</h2>
        <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", marginBottom: "0.5rem" }}>
          <button
            type="button"
            disabled={!mutationsEnabled}
            onClick={() =>
              void client
                .enableWol()
                .then((r) => {
                  setActionOutput(JSON.stringify(r, null, 2));
                  return refresh();
                })
                .catch((e) => setError(String(e)))
            }
          >
            Arm Wake-on-LAN
          </button>
          <button
            type="button"
            disabled={!mutationsEnabled}
            onClick={() =>
              void client
                .setSleepDaemon(!sleepDaemon.enabled)
                .then((r) => {
                  setActionOutput(JSON.stringify(r, null, 2));
                  return refresh();
                })
                .catch((e) => setError(String(e)))
            }
          >
            {sleepDaemon.enabled ? "Disable Sleep Daemon" : "Enable Sleep Daemon"}
          </button>
        </div>
        <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
          <input
            type="number"
            min={1}
            step={1}
            value={idleTimeoutMin}
            onChange={(e) => setIdleTimeoutMin(e.target.value)}
            placeholder="Idle timeout (min)"
          />
          <input type="number" value={pollInterval} onChange={(e) => setPollInterval(e.target.value)} placeholder="poll_interval_s" />
          <input type="number" step="0.05" value={maxLoad} onChange={(e) => setMaxLoad(e.target.value)} placeholder="max_load_per_core" />
          <input type="number" value={maxGpuBusy} onChange={(e) => setMaxGpuBusy(e.target.value)} placeholder="max_gpu_busy_percent" />
          <input value={watchedPorts} onChange={(e) => setWatchedPorts(e.target.value)} placeholder="watched_tcp_ports" />
          <input value={stopServices} onChange={(e) => setStopServices(e.target.value)} placeholder="stop_services_before_sleep" />
          <label>
            <input type="checkbox" checked={ignoreVram} onChange={(e) => setIgnoreVram(e.target.checked)} /> Ignore VRAM
          </label>
          <label>
            <input type="checkbox" checked={requireWol} onChange={(e) => setRequireWol(e.target.checked)} /> Require WoL
          </label>
          <button
            type="button"
            disabled={!mutationsEnabled}
            onClick={() =>
              void client
                .updatePowerConfig({
                  idle_timeout_s: Math.max(60, Math.round(Number(idleTimeoutMin) * 60)),
                  poll_interval_s: Number(pollInterval),
                  max_load_per_core: Number(maxLoad),
                  max_gpu_busy_percent: Number(maxGpuBusy),
                  watched_tcp_ports: watchedPorts
                    .split(",")
                    .map((s) => Number(s.trim()))
                    .filter((n) => !Number.isNaN(n) && n > 0),
                  stop_services_before_sleep: stopServices
                    .split(",")
                    .map((s) => s.trim())
                    .filter(Boolean),
                  ignore_vram_residency: ignoreVram,
                  require_wol_armed: requireWol
                })
                .then((r) => {
                  setActionOutput(JSON.stringify(r, null, 2));
                  return refresh();
                })
                .catch((e) => setError(String(e)))
            }
          >
            Save Power Policy
          </button>
        </div>
      </section>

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
              disabled={!mutationsEnabled}
              onClick={() => void client.selectProfile(p.name).then(() => refresh()).catch((e) => setError(String(e)))}
            >
              {p.name}
            </button>
          ))}
        </div>
      </section>

      <section style={{ marginBottom: "1.25rem" }}>
        <h2>Diagnostics, Topology, Network, Radiance, Power/WoL, APT &amp; Rollback</h2>
        <pre>{JSON.stringify({ diagnostics, topology, network, radiance, powerStatus, aptStatus, rollback }, null, 2)}</pre>
      </section>
    </div>
  );
}
