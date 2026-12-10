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

type NavRoute = "dashboard" | "radiance" | "network" | "power" | "tuples" | "profiles" | "diagnostics";

interface NavEntry {
  id: NavRoute;
  label: string;
  icon: string;
  section: string;
}

const NAV_ITEMS: NavEntry[] = [
  { id: "dashboard", label: "Dashboard", icon: "■", section: "Overview" },
  { id: "radiance", label: "Radiance", icon: "◆", section: "Inference" },
  { id: "network", label: "Network", icon: "🌐", section: "System" },
  { id: "power", label: "Power & WoL", icon: "⚡", section: "System" },
  { id: "tuples", label: "Tuples & Gate", icon: "★", section: "System" },
  { id: "profiles", label: "TuneD Profiles", icon: "⚙", section: "System" },
  { id: "diagnostics", label: "Diagnostics", icon: "⊙", section: "Hardware" }
];

function Switch({
  label,
  checked,
  disabled,
  onChange
}: {
  label: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (next: boolean) => void;
}) {
  return (
    <div className="sg-switch">
      <button
        type="button"
        role="switch"
        className="sg-switch__track"
        aria-checked={checked}
        disabled={disabled}
        onClick={() => onChange(!checked)}
      >
        <span className="sg-switch__thumb" />
      </button>
      <span>{label}</span>
    </div>
  );
}

export function App() {
  const [route, setRoute] = useState<NavRoute>("dashboard");
  const [collapsed, setCollapsed] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    const saved = localStorage.getItem("smoothllm_theme");
    return saved === "dark" ? "dark" : "light";
  });
  const [token, setToken] = useState<string>(() => sessionStorage.getItem("smoothllm_admin_token") ?? "");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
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

  // Power policy form state (minutes in UI)
  const [idleTimeoutMin, setIdleTimeoutMin] = useState("15");
  const [pollInterval, setPollInterval] = useState("30");
  const [maxLoad, setMaxLoad] = useState("0.2");
  const [maxGpuBusy, setMaxGpuBusy] = useState("5");
  const [watchedPorts, setWatchedPorts] = useState("22, 8000, 8080, 11434");
  const [stopServices, setStopServices] = useState("radiance.service");
  const [ignoreVram, setIgnoreVram] = useState(true);
  const [requireWol, setRequireWol] = useState(true);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("smoothllm_theme", theme);
  }, [theme]);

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
  const sleepDaemon = (powerStatus?.sleep_daemon ?? {}) as { enabled?: boolean; active?: boolean; active_state?: string };
  const sections = ["Overview", "Inference", "Hardware", "System"];

  return (
    <div className={`app-container${collapsed ? " collapsed" : ""}`}>
      <aside className="sidebar" aria-label="Primary Navigation">
        <div className="sidebar-header">
          <span className="logo">{collapsed ? "SL" : "SmoothLLM"}</span>
          <button type="button" className="toggle-btn" onClick={() => setCollapsed((c) => !c)}>
            ☰
          </button>
        </div>
        <nav className="nav-sections">
          {sections.map((sec) => {
            const items = NAV_ITEMS.filter((i) => i.section === sec);
            if (items.length === 0) return null;
            return (
              <div key={sec}>
                {!collapsed && <div className="section-label">{sec}</div>}
                {items.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={`nav-item${route === item.id ? " active" : ""}`}
                    onClick={() => setRoute(item.id)}
                  >
                    <span className="nav-icon">{item.icon}</span>
                    {!collapsed && <span className="nav-label">{item.label}</span>}
                  </button>
                ))}
              </div>
            );
          })}
        </nav>
      </aside>

      <div className="main-area">
        <header className="top-bar">
          <strong>SmoothLLM</strong>
          <span className={`badge ${mutationsEnabled ? "ok" : "warn"}`}>
            {health ? (mutationsEnabled ? "mutations: enabled" : "read-only") : "connecting..."}
          </span>
          <div className="top-bar-spacer" />
          <input
            type="password"
            placeholder="Bearer token"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            style={{ width: 160, padding: "5px 9px", fontSize: 12 }}
          />
          <button
            type="button"
            className="btn sm"
            onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
          >
            {theme === "dark" ? "☀ Light" : "☾ Dark"}
          </button>
          <button type="button" className="btn sm primary" onClick={() => void refresh()}>
            Refresh
          </button>
        </header>

        <main className="content">
          <div className="content-inner">
            {error && <div role="alert" className="sg-notice danger">{error}</div>}
            {notice && <div className="sg-notice">{notice}</div>}

            {route === "dashboard" && (
              <>
                <div className="sg-page-title">
                  <div className="sg-page-title__row">
                    <h1 className="sg-page-title__heading">Dashboard</h1>
                  </div>
                  <div className="sg-page-title__status">
                    SmoothLLM {health?.version ?? ""} · Active TuneD profile: {activeProfile ?? "none"}
                  </div>
                </div>

                <div className="cards">
                  <div className="card">
                    <div className="card-label">Radiance Inference</div>
                    <div className={`card-value ${radiance?.service.active ? "healthy" : "degraded"}`}>
                      {radiance?.service.active ? "Active" : (radiance?.service.active_state ?? "Unknown")}
                    </div>
                    <div className="card-detail">
                      {String(radiance?.config["kv-cache-dtype"] ?? "—")} @ {String(radiance?.config["max-num-seqs"] ?? "—")} · TP {String(radiance?.config.tp ?? "—")}
                    </div>
                  </div>
                  <div className="card">
                    <div className="card-label">Idle Auto-Sleep</div>
                    <div className={`card-value ${sleepDaemon.active ? "healthy" : "degraded"}`}>
                      {sleepDaemon.active ? `${idleTimeoutMin} min` : "Off"}
                    </div>
                    <div className="card-detail">
                      WoL: {powerStatus?.wol_ready ? "armed" : "not armed"}
                    </div>
                  </div>
                  <div className="card">
                    <div className="card-label">Network</div>
                    <div className="card-value healthy">
                      {(network?.interfaces ?? []).filter((n) => n.operstate === "up").length} / {(network?.interfaces ?? []).length} Up
                    </div>
                    <div className="card-detail">
                      {(network?.interfaces ?? []).map((n) => `${n.interface} (${n.mode})`).join(" · ")}
                    </div>
                  </div>
                </div>
              </>
            )}

            {route === "radiance" && (
              <>
                <div className="sg-page-title">
                  <div className="sg-page-title__row">
                    <h1 className="sg-page-title__heading">Radiance Inference Server</h1>
                    <div className="sg-page-title__actions">
                      {(["start", "restart", "stop"] as const).map((act) => (
                        <button
                          key={act}
                          type="button"
                          className={`btn sm ${act === "stop" ? "danger" : act === "restart" ? "primary" : ""}`}
                          disabled={!mutationsEnabled}
                          onClick={() =>
                            void client
                              .controlRadianceService(act)
                              .then(() => {
                                setNotice(`radiance.service ${act} completed`);
                                return refresh();
                              })
                              .catch((e) => setError(String(e)))
                          }
                        >
                          {act}
                        </button>
                      ))}
                    </div>
                  </div>
                  <div className="sg-page-title__status">
                    Service: {radiance?.service.active_state ?? "unknown"} · {radiance?.config_path ?? "/etc/smoothllm/radiance.yaml"}
                  </div>
                </div>

                <div className="sg-panel">
                  <h3>Inference Configuration</h3>
                  <div className="form-grid">
                    <label className="sg-field">
                      <span className="sg-field__label">KV Cache Dtype</span>
                      <select value={radKvDtype} onChange={(e) => setRadKvDtype(e.target.value)} disabled={!mutationsEnabled}>
                        {["i8", "bf16", "f16", "fp8", "q8_0", "f32"].map((dt) => (
                          <option key={dt} value={dt}>{dt}</option>
                        ))}
                      </select>
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Slots (max-num-seqs)</span>
                      <input type="number" value={radSlots} onChange={(e) => setRadSlots(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Max Context (max-model-len)</span>
                      <input type="number" value={radMaxLen} onChange={(e) => setRadMaxLen(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Tensor Parallel (tp)</span>
                      <input type="number" value={radTp} onChange={(e) => setRadTp(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                  </div>
                  <div className="btn-row" style={{ marginBottom: 14 }}>
                    <Switch label="Restart radiance.service after saving" checked={radRestart} disabled={!mutationsEnabled} onChange={setRadRestart} />
                  </div>
                  <div className="btn-row">
                    <button
                      type="button"
                      className="btn primary"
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
                          .then(() => {
                            setNotice("Saved Radiance configuration");
                            return refresh();
                          })
                          .catch((e) => setError(String(e)))
                      }
                    >
                      Save &amp; Apply
                    </button>
                  </div>
                </div>

                <div className="sg-panel">
                  <h3>Raw radiance.yaml</h3>
                  <label className="sg-field">
                    <span className="sg-field__label">YAML Contents</span>
                    <textarea value={radRawYaml} onChange={(e) => setRadRawYaml(e.target.value)} disabled={!mutationsEnabled} />
                  </label>
                  <div className="btn-row" style={{ marginTop: 12 }}>
                    <button
                      type="button"
                      className="btn primary"
                      disabled={!mutationsEnabled}
                      onClick={() =>
                        void client
                          .configureRadiance({ raw_yaml: radRawYaml, restart: radRestart })
                          .then(() => {
                            setNotice("Saved raw radiance.yaml");
                            return refresh();
                          })
                          .catch((e) => setError(String(e)))
                      }
                    >
                      Save Raw YAML
                    </button>
                  </div>
                </div>
              </>
            )}

            {route === "network" && (
              <>
                <div className="sg-page-title">
                  <div className="sg-page-title__row">
                    <h1 className="sg-page-title__heading">Network</h1>
                  </div>
                  <div className="sg-page-title__status">Physical wired Ethernet interfaces managed by systemd-networkd</div>
                </div>

                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Interface</th>
                      <th>Status</th>
                      <th>Mode</th>
                      <th>IPv4</th>
                      <th>MAC</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(network?.interfaces ?? []).map((n) => (
                      <tr key={n.interface}>
                        <td className="mono">{n.interface}</td>
                        <td><span className={`badge ${n.operstate === "up" ? "ok" : "warn"}`}>{n.operstate}</span></td>
                        <td><span className={`badge ${n.mode === "static" ? "info" : ""}`}>{n.mode.toUpperCase()}</span></td>
                        <td className="mono">{n.addresses.filter((a) => a.family === "inet").map((a) => a.address).join(", ") || "—"}</td>
                        <td className="mono">{n.mac}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>

                <div className="sg-panel">
                  <h3>Configure Interface</h3>
                  <div className="form-grid">
                    <label className="sg-field">
                      <span className="sg-field__label">Interface</span>
                      <select value={netIface} onChange={(e) => setNetIface(e.target.value)} disabled={!mutationsEnabled}>
                        {(network?.interfaces ?? []).map((n) => (
                          <option key={n.interface} value={n.interface}>{n.interface} ({n.mac})</option>
                        ))}
                      </select>
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Mode</span>
                      <select value={netMode} onChange={(e) => setNetMode(e.target.value as "static" | "dhcp")} disabled={!mutationsEnabled}>
                        <option value="static">Static IP</option>
                        <option value="dhcp">DHCP</option>
                      </select>
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Address (CIDR)</span>
                      <input value={netAddr} onChange={(e) => setNetAddr(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Gateway</span>
                      <input value={netGw} onChange={(e) => setNetGw(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">DNS</span>
                      <input value={netDns} onChange={(e) => setNetDns(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Metric</span>
                      <input type="number" value={netMetric} onChange={(e) => setNetMetric(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                  </div>
                  <button
                    type="button"
                    className="btn primary"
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
                        .then(() => {
                          setNotice(`Configured ${netIface} (${netMode})`);
                          return refresh();
                        })
                        .catch((e) => setError(String(e)))
                    }
                  >
                    Apply Network Config
                  </button>
                </div>
              </>
            )}

            {route === "power" && (
              <>
                <div className="sg-page-title">
                  <div className="sg-page-title__row">
                    <h1 className="sg-page-title__heading">Power, Wake-on-LAN &amp; Idle Auto-Sleep</h1>
                    <div className="sg-page-title__actions">
                      <button
                        type="button"
                        className="btn sm"
                        disabled={!mutationsEnabled}
                        onClick={() =>
                          void client
                            .enableWol()
                            .then(() => {
                              setNotice("Armed Wake-on-LAN");
                              return refresh();
                            })
                            .catch((e) => setError(String(e)))
                        }
                      >
                        Arm Wake-on-LAN
                      </button>
                    </div>
                  </div>
                </div>

                <div className="sg-panel">
                  <h3>Idle Auto-Sleep Daemon</h3>
                  <Switch
                    label={`Enable smoothllm-sleepd.service (${sleepDaemon.active_state ?? "unknown"})`}
                    checked={Boolean(sleepDaemon.enabled)}
                    disabled={!mutationsEnabled}
                    onChange={(next) =>
                      void client
                        .setSleepDaemon(next)
                        .then(() => {
                          setNotice(`Idle sleep daemon ${next ? "enabled" : "disabled"}`);
                          return refresh();
                        })
                        .catch((e) => setError(String(e)))
                    }
                  />
                </div>

                <div className="sg-panel">
                  <h3>Idle Auto-Sleep Policy</h3>
                  <div className="form-grid">
                    <label className="sg-field">
                      <span className="sg-field__label">Idle Timeout (min)</span>
                      <input type="number" min={1} step={1} value={idleTimeoutMin} onChange={(e) => setIdleTimeoutMin(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Poll Interval (s)</span>
                      <input type="number" value={pollInterval} onChange={(e) => setPollInterval(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Max Load / Core</span>
                      <input type="number" step="0.05" value={maxLoad} onChange={(e) => setMaxLoad(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Max GPU Busy (%)</span>
                      <input type="number" value={maxGpuBusy} onChange={(e) => setMaxGpuBusy(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Watched TCP Ports</span>
                      <input value={watchedPorts} onChange={(e) => setWatchedPorts(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                    <label className="sg-field">
                      <span className="sg-field__label">Stop Services Before Sleep</span>
                      <input value={stopServices} onChange={(e) => setStopServices(e.target.value)} disabled={!mutationsEnabled} />
                    </label>
                  </div>
                  <div className="btn-row" style={{ marginBottom: 14, gap: 20 }}>
                    <Switch label="Ignore VRAM residency" checked={ignoreVram} disabled={!mutationsEnabled} onChange={setIgnoreVram} />
                    <Switch label="Require WoL armed" checked={requireWol} disabled={!mutationsEnabled} onChange={setRequireWol} />
                  </div>
                  <button
                    type="button"
                    className="btn primary"
                    disabled={!mutationsEnabled}
                    onClick={() =>
                      void client
                        .updatePowerConfig({
                          idle_timeout_s: Math.max(60, Math.round(Number(idleTimeoutMin) * 60)),
                          poll_interval_s: Number(pollInterval),
                          max_load_per_core: Number(maxLoad),
                          max_gpu_busy_percent: Number(maxGpuBusy),
                          watched_tcp_ports: watchedPorts.split(",").map((s) => Number(s.trim())).filter((n) => !Number.isNaN(n) && n > 0),
                          stop_services_before_sleep: stopServices.split(",").map((s) => s.trim()).filter(Boolean),
                          ignore_vram_residency: ignoreVram,
                          require_wol_armed: requireWol
                        })
                        .then(() => {
                          setNotice(`Saved power policy (${idleTimeoutMin} min timeout)`);
                          return refresh();
                        })
                        .catch((e) => setError(String(e)))
                    }
                  >
                    Save Power Policy
                  </button>
                </div>
              </>
            )}

            {route === "tuples" && (
              <>
                <div className="sg-page-title">
                  <div className="sg-page-title__row">
                    <h1 className="sg-page-title__heading">Qualification Tuples &amp; Gate</h1>
                  </div>
                </div>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Tuple ID</th>
                      <th>Tier</th>
                      <th>Milestone</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {tuples.map((t) => (
                      <tr key={t.tuple_id}>
                        <td className="mono">{t.tuple_id}</td>
                        <td><span className="badge info">{t.tier}</span></td>
                        <td>{t.milestone}</td>
                        <td>
                          <div className="btn-row">
                            <button type="button" className="btn sm" onClick={() => void client.verifyTuple(t.tuple_id).then(setTupleResult).catch((e) => setError(String(e)))}>
                              Verify
                            </button>
                            <button type="button" className="btn sm primary" onClick={() => void client.gateTuple(t.tuple_id).then(setTupleResult).catch((e) => setError(String(e)))}>
                              Run Gate
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {tupleResult && (
                  <div className="sg-panel">
                    <h3>{tupleResult.tuple_id} ({tupleResult.passed ? "PASSED" : "FAILED"})</h3>
                    <pre className="code-block">{JSON.stringify(tupleResult, null, 2)}</pre>
                  </div>
                )}
              </>
            )}

            {route === "profiles" && (
              <>
                <div className="sg-page-title">
                  <div className="sg-page-title__row">
                    <h1 className="sg-page-title__heading">TuneD Profiles</h1>
                  </div>
                  <div className="sg-page-title__status">Active: {activeProfile ?? "none"}</div>
                </div>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Profile</th>
                      <th>Summary</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {profiles.map((p) => (
                      <tr key={p.name}>
                        <td className="mono">{p.name}</td>
                        <td>{p.summary}</td>
                        <td>
                          <button
                            type="button"
                            className={`btn sm ${p.name === activeProfile ? "" : "primary"}`}
                            disabled={!mutationsEnabled || p.name === activeProfile}
                            onClick={() => void client.selectProfile(p.name).then(() => refresh()).catch((e) => setError(String(e)))}
                          >
                            {p.name === activeProfile ? "Active" : "Activate"}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}

            {route === "diagnostics" && (
              <>
                <div className="sg-page-title">
                  <div className="sg-page-title__row">
                    <h1 className="sg-page-title__heading">Diagnostics &amp; Raw Telemetry</h1>
                  </div>
                </div>
                <details className="sg-disclosure" open>
                  <summary>Raw Host JSON (Diagnostics, Topology, APT, Rollback)</summary>
                  <pre className="code-block">{JSON.stringify({ diagnostics, topology, aptStatus, rollback }, null, 2)}</pre>
                </details>
              </>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}
