export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  mutations_enabled: boolean;
}

export interface CheckResult {
  name: string;
  status: "pass" | "warn" | "fail";
  detail: string;
}

export interface GateOrVerifyResponse {
  tuple_id: string;
  tier: string;
  passed: boolean;
  summary: { pass: number; warn: number; fail: number };
  checks: CheckResult[];
}

export interface TupleSummary {
  tuple_id: string;
  milestone: string;
  tier: string;
  checked_date: string;
  source_file: string;
}

export interface ProfileSummary {
  name: string;
  path: string;
  summary: string;
  include: string;
  source_dir: string;
}

export interface NetworkInterfaceInfo {
  interface: string;
  mac: string;
  operstate: string;
  carrier: boolean | null;
  speed_mbps: number | null;
  duplex: string | null;
  driver: string | null;
  mode: "static" | "dhcp";
  addresses: Array<{ family: string; address: string; local: string; prefixlen: number }>;
  gateway: string | null;
  metric: number | null;
  static_config: {
    file: string;
    address: string | null;
    gateway: string | null;
    dns: string[];
    metric: number | null;
  } | null;
}

export interface NetworkStatusResponse {
  schema_version: number;
  interfaces: NetworkInterfaceInfo[];
  default_routes: Array<Record<string, unknown>>;
}

export interface RadianceStatusResponse {
  schema_version: number;
  installed: boolean;
  binary_path: string;
  config_path: string;
  config_exists: boolean;
  config: Record<string, unknown>;
  raw_yaml: string;
  service: {
    unit: string;
    enabled: boolean;
    active: boolean;
    enabled_state: string;
    active_state: string;
  };
}

export interface PowerConfigPayload {
  idle_timeout_s?: number;
  poll_interval_s?: number;
  max_load_per_core?: number;
  max_gpu_busy_percent?: number;
  max_vram_used_ratio?: number;
  ignore_vram_residency?: boolean;
  watched_tcp_ports?: number[];
  require_wol_armed?: boolean;
  stop_services_before_sleep?: string[];
  dry_run?: boolean;
}

export class SmoothLLMApiClient {
  constructor(private readonly getToken: () => string) {}

  private async request<T>(path: string, method = "GET", body?: unknown): Promise<T> {
    const headers: Record<string, string> = {};
    const token = this.getToken().trim();
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
    const init: RequestInit = { method, headers };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    const resp = await fetch(path, init);
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error((data as { error?: string }).error ?? `HTTP ${resp.status}`);
    }
    return data as T;
  }

  health(): Promise<HealthResponse> {
    return this.request("/api/v1/health");
  }

  diagnostics(): Promise<Record<string, unknown>> {
    return this.request("/api/v1/diagnostics");
  }

  topology(): Promise<Record<string, unknown>> {
    return this.request("/api/v1/topology");
  }

  aptStatus(): Promise<Record<string, unknown>> {
    return this.request("/api/v1/apt");
  }

  powerStatus(): Promise<Record<string, unknown>> {
    return this.request("/api/v1/power");
  }

  enableWol(interfaceName?: string, dryRun = false): Promise<Record<string, unknown>> {
    return this.request("/api/v1/power/enable-wol", "POST", {
      ...(interfaceName ? { interface: interfaceName } : {}),
      dry_run: dryRun
    });
  }

  updatePowerConfig(payload: PowerConfigPayload): Promise<Record<string, unknown>> {
    return this.request("/api/v1/power/config", "POST", payload);
  }

  setSleepDaemon(enabled: boolean, dryRun = false): Promise<Record<string, unknown>> {
    return this.request("/api/v1/power/sleep-daemon", "POST", { enabled, dry_run: dryRun });
  }

  setAmdDpmPolicy(policy: "compute_auto" | "layer_split_high" | "restore"): Promise<Record<string, unknown>> {
    return this.request("/api/v1/power/dpm", "POST", { policy });
  }

  network(): Promise<NetworkStatusResponse> {
    return this.request("/api/v1/network");
  }

  configureNetwork(payload: {
    interface: string;
    mode: "static" | "dhcp";
    address?: string;
    gateway?: string;
    dns?: string | string[];
    metric?: number;
    dry_run?: boolean;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/network/configure", "POST", payload);
  }

  radiance(): Promise<RadianceStatusResponse> {
    return this.request("/api/v1/radiance");
  }

  configureRadiance(payload: {
    kv_cache_dtype?: string;
    max_num_seqs?: number;
    max_model_len?: number;
    tp?: number;
    raw_yaml?: string;
    restart?: boolean;
    dry_run?: boolean;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/radiance/configure", "POST", payload);
  }

  controlRadianceService(
    action: "start" | "stop" | "restart" | "enable" | "disable",
    dryRun = false
  ): Promise<Record<string, unknown>> {
    return this.request("/api/v1/radiance/service", "POST", { action, dry_run: dryRun });
  }

  tuples(): Promise<{ tuples: TupleSummary[] }> {
    return this.request("/api/v1/tuples");
  }

  recommendTuples(): Promise<Record<string, unknown>> {
    return this.request("/api/v1/tuples/recommend");
  }

  verifyTuple(tupleId: string): Promise<GateOrVerifyResponse> {
    return this.request(`/api/v1/tuples/${encodeURIComponent(tupleId)}/verify`);
  }

  gateTuple(tupleId: string): Promise<GateOrVerifyResponse> {
    return this.request(`/api/v1/tuples/${encodeURIComponent(tupleId)}/gate`);
  }

  rollback(): Promise<Record<string, unknown>> {
    return this.request("/api/v1/rollback");
  }

  rollbackPlan(): Promise<Record<string, unknown>> {
    return this.request("/api/v1/rollback/plan");
  }

  profiles(): Promise<{ active_profile: string | null; profiles: ProfileSummary[] }> {
    return this.request("/api/v1/profiles");
  }

  selectProfile(profile: string, dryRun = false): Promise<Record<string, unknown>> {
    return this.request("/api/v1/profiles/select", "POST", { profile, dry_run: dryRun });
  }

  benchmarks(): Promise<{ benchmarks: Array<Record<string, unknown>> }> {
    return this.request("/api/v1/benchmarks");
  }

  benchmarkDetail(filename: string): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/benchmarks/${encodeURIComponent(filename)}`);
  }
}
