/** Typed OpenAPI client for smoothllm-admin /api/v1/* with cookie sessions + CSRF header. */

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  mutations_enabled: boolean;
  auth_required?: boolean;
}

export interface AuthMeResponse {
  authenticated: boolean;
  username: string;
  role: string;
  auth_method: string;
  csrf_token: string | null;
  must_change_password: boolean;
  auth_required: boolean;
  mutations_enabled: boolean;
}

export interface LoginResponse {
  authenticated: boolean;
  username: string;
  role: string;
  must_change_password: boolean;
  csrf_token: string;
  idle_timeout_seconds: number;
}

export interface ApiTokenItem {
  id: string;
  name: string;
  actor: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  active: boolean;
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

export interface InventoryDevice {
  device_id: string;
  vendor: string;
  pci_vendor_id: string | null;
  pci_device_id: string | null;
  arch: string | null;
  numa_node: number | null;
  total_vram_bytes: number | null;
  used_vram_bytes: number | null;
  free_vram_bytes: number | null;
  uuid?: string | null;
  compute_capability?: [number, number] | null;
  reserved_vram_bytes?: number;
  available_for_admission_bytes?: number | null;
}

export interface InventoryResponse {
  total_ram_bytes: number | null;
  available_ram_bytes: number | null;
  devices: InventoryDevice[];
}

export interface SupportedAimeeModel {
  adapter_id: string;
  display_name: string;
  family: string;
  architecture_summary: string;
  is_hybrid_deltanet: boolean;
  recommended_prefix_cache_mib: number;
  checkpoint_slots: number;
  estimated_slot_snapshot_bytes: number;
  default_qualification_tier: string;
  is_moe: boolean;
}

export interface AimeeNativePolicyInput {
  enabled: boolean;
  store?: "all" | "user" | "kb";
  limit_tokens?: number;
  native_tools?: boolean;
  native_budget_tokens?: number;
  warm_on_cold?: boolean;
  ingest_conversations?: boolean;
}

export interface ModelItem {
  id: string;
  name: string;
  source_uri: string;
  revision: string;
  license: string;
  architecture: string;
  metadata: Record<string, unknown>;
  aimee_native_adapter_id: string | null;
  local_path: string;
  size_bytes: number;
  created_at: string;
  updated_at: string;
}

export interface DeploymentRuntime {
  systemd_unit: string;
  pid: number | null;
  actual_vram_bytes: number;
  actual_ram_bytes: number;
  readiness: string;
  health_checked_at: string | null;
  aimee_native_unit: string;
  aimee_native_health: string;
  last_error: string;
  updated_at: string;
}

export type EngineId = "smoothinfer" | "radiance" | "llamacpp";

export interface SmoothinferStatusResponse {
  schema_version: number;
  installed: boolean;
  binary_path: string;
  version: string;
  backends_dir: string;
  backends: string[];
  plugins: string[];
  xdna_kernels_present: boolean;
  supported_formats: string[];
  config_path: string;
  config_exists: boolean;
  config: Record<string, unknown>;
  port: number;
  unix_socket: string;
  live: {
    healthy: boolean;
    endpoint: string;
    models: string[];
    native_banks: unknown[];
    native_bank_count: number;
    conversation_ingest?: {
      enabled: boolean;
      bridge_port: number;
      aimee_transport?: string;
      telemetry: {
        turns_enqueued?: number;
        transcripts_ok?: number;
        transcripts_err?: number;
        memories_ok?: number;
        memories_err?: number;
        skipped?: number;
        dropped_queue_full?: number;
        deduplicated?: number;
      } | null;
    };
  };
  service: { unit: string; enabled: boolean; active: boolean; enabled_state: string; active_state: string };
  aimee_native_service: { unit: string; enabled: boolean; active: boolean; enabled_state: string; active_state: string };
}

export interface DeploymentItem {
  id: string;
  alias: string;
  model_id: string;
  artifact_id: string | null;
  engine: EngineId;
  engine_version: string;
  config: Record<string, unknown>;
  device_pool: string[];
  priority: number;
  startup_policy: string;
  wake_policy: string;
  desired_state: string;
  mutex_group?: string;
  revision: number;
  created_at: string;
  updated_at: string;
  runtime: DeploymentRuntime | null;
  revisions?: Array<{ revision: number; created_at: string; actor: string }>;
}

export interface OperationItem {
  id: string;
  kind: string;
  target_id: string;
  state: "queued" | "running" | "cancelling" | "succeeded" | "failed" | "cancelled";
  progress_current: number;
  progress_total: number;
  progress_message: string;
  error_code: string;
  error_summary: string;
  log_path: string;
  started_at: string;
  updated_at: string;
  finished_at: string | null;
}

export interface ScheduleItem {
  id: string;
  deployment_id: string;
  kind: "manual" | "startup" | "on_demand" | "window";
  spec: Record<string, unknown>;
  timezone: string;
  missed_event_policy: "skip" | "run_once_if_within_window";
  preemption_policy: "never_preempt" | "drain_lower_priority";
  enabled: boolean;
  evaluation?: Record<string, unknown>;
}

export interface PackageSnapshotItem {
  id: string;
  engine: string;
  packages: string[];
  package_versions: Record<string, string>;
  deployment_revisions: Record<string, number>;
  artifact_ids: string[];
  notes: string;
  actor: string;
  created_at: string;
}

export interface EngineSummary {
  engine_id: EngineId;
  installation: {
    installed: boolean;
    binary_path: string;
    version: string;
    backends: string[];
    plugins: Record<string, string[]>;
  };
  capabilities: {
    highest_tier: string;
    entries: Array<{
      backend: string;
      device_arch: string;
      feature: string;
      qualification_tier: string;
      notes: string;
    }>;
    supported_options: string[];
    aimee_native_subcommand: string;
  };
}

export interface AimeeStatusResponse {
  transport?: "unix" | "mtls" | "unconfigured";
  cli: { installed: boolean; binary_path: string; version: string | null };
  embedded_binary?: { installed: boolean; binary_path: string; version: string | null };
  native_launcher: { installed: boolean; binary_path: string; version: string | null };
  embedded_installer?: { installed: boolean; binary_path: string };
  embedded_uds?: {
    socket_path: string;
    ready: boolean;
    exists: boolean | null;
    is_socket: boolean | null;
    mode: string | null;
    parent_mode: string | null;
    issues: string[];
  };
  local_server: {
    unit: string;
    active_state: string;
    active: boolean;
    deployment_profile?: string;
    embedded_socket?: string;
    mtls_port: number;
    web_port: number;
    web_base_path?: string;
    web_url_path?: string;
  };
  aims_memory?: {
    bundle_installed: boolean;
    provisioned: boolean;
    native_memory_ready: boolean;
  };
  trusted_proxy_sso?: {
    configured: boolean;
    secret_file: string;
    user_header: string;
  };
  enrollment: {
    mode: "local" | "remote";
    endpoint_host: string;
    endpoint_port: number;
    profile_dir: string;
    status: string;
    last_verified_at: string | null;
  };
  mtls_profile: { enrolled: boolean; secure: boolean; issues: string[] };
  fail_closed_warning: string | null;
  supported_models: SupportedAimeeModel[];
  active_bridges: Array<{
    deployment_id: string;
    alias: string;
    engine: string;
    unit: string;
    health: string;
  }>;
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
  private csrfToken: string | null = null;

  setCsrfToken(token: string | null): void {
    this.csrfToken = token;
  }

  private async request<T>(path: string, method = "GET", body?: unknown, extraHeaders?: Record<string, string>): Promise<T> {
    const headers: Record<string, string> = { ...(extraHeaders ?? {}) };
    if (this.csrfToken && method !== "GET" && method !== "HEAD") {
      headers["X-SmoothLLM-CSRF"] = this.csrfToken;
    }
    const init: RequestInit = {
      method,
      headers,
      credentials: "same-origin",
    };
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

  // Auth & tokens
  health(): Promise<HealthResponse> {
    return this.request("/api/v1/health");
  }

  async login(username: string, password: string): Promise<LoginResponse> {
    const res = await this.request<LoginResponse>("/api/v1/auth/login", "POST", { username, password });
    this.csrfToken = res.csrf_token;
    return res;
  }

  async logout(): Promise<void> {
    await this.request("/api/v1/auth/logout", "POST", {});
    this.csrfToken = null;
  }

  async authMe(): Promise<AuthMeResponse> {
    const res = await this.request<AuthMeResponse>("/api/v1/auth/me");
    if (res.csrf_token) {
      this.csrfToken = res.csrf_token;
    }
    return res;
  }

  changePassword(current_password: string, new_password: string): Promise<Record<string, unknown>> {
    return this.request("/api/v1/auth/password", "POST", { current_password, new_password });
  }

  listApiTokens(): Promise<{ tokens: ApiTokenItem[] }> {
    return this.request("/api/v1/auth/tokens");
  }

  createApiToken(name: string): Promise<ApiTokenItem & { token: string }> {
    return this.request("/api/v1/auth/tokens", "POST", { name });
  }

  revokeApiToken(tokenId: string): Promise<{ revoked: boolean }> {
    return this.request(`/api/v1/auth/tokens/${encodeURIComponent(tokenId)}`, "DELETE");
  }

  // Managed inference: engines, models, deployments, scheduling, operations, Aimee
  engines(): Promise<{
    engines: EngineSummary[];
    smoothinfer?: SmoothinferStatusResponse;
    legacy_radiance: Record<string, unknown>;
    package_snapshots?: PackageSnapshotItem[];
  }> {
    return this.request("/api/v1/engines");
  }

  smoothinfer(probeLive = true): Promise<SmoothinferStatusResponse> {
    return this.request(`/api/v1/smoothinfer?probe_live=${probeLive ? "1" : "0"}`);
  }

  smoothinferDevices(reprobe = false): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/smoothinfer/devices${reprobe ? "?reprobe=1" : ""}`);
  }

  smoothinferConfigure(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request("/api/v1/smoothinfer/configure", "POST", payload);
  }

  smoothinferService(
    action: "start" | "stop" | "restart" | "enable" | "disable",
    dryRun = false
  ): Promise<Record<string, unknown>> {
    return this.request("/api/v1/smoothinfer/service", "POST", { action, dry_run: dryRun });
  }

  installEnginePackages(
    engineId: string,
    packages: string[],
    dryRun = false,
    action: "install" | "upgrade" = "install"
  ): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/engines/${encodeURIComponent(engineId)}/install`, "POST", {
      packages,
      action,
      dry_run: dryRun,
    });
  }

  packageSnapshots(engine?: string): Promise<{ snapshots: PackageSnapshotItem[] }> {
    const q = engine ? `?engine=${encodeURIComponent(engine)}` : "";
    return this.request(`/api/v1/packages/snapshots${q}`);
  }

  rollbackEnginePackages(
    engineId: string,
    payload: { snapshot_id?: string; rollback_deployments?: boolean; dry_run?: boolean } = {}
  ): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/engines/${encodeURIComponent(engineId)}/rollback`, "POST", payload);
  }

  models(): Promise<{ models: ModelItem[] }> {
    return this.request("/api/v1/models");
  }

  modelDetail(modelId: string): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/models/${encodeURIComponent(modelId)}`);
  }

  importModel(payload: {
    local_path: string;
    name?: string;
    license?: string;
    quantization?: string;
    metadata?: Record<string, unknown>;
  }): Promise<{ model: ModelItem }> {
    return this.request("/api/v1/models/import", "POST", payload);
  }

  downloadModel(payload: {
    source_uri: string;
    name?: string;
    revision?: string;
    hf_token?: string;
    metadata?: Record<string, unknown>;
    dry_run?: boolean;
    async?: boolean;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/models/download", "POST", payload);
  }

  deleteModel(modelId: string): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/models/${encodeURIComponent(modelId)}`, "DELETE");
  }

  prepareArtifact(
    modelId: string,
    payload: { engine: string; quantization?: string; target_arch?: string; dry_run?: boolean; async?: boolean }
  ): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/models/${encodeURIComponent(modelId)}/prepare`, "POST", payload);
  }

  artifacts(): Promise<{ artifacts: Array<Record<string, unknown>>; reclaim_preview: Record<string, unknown> }> {
    return this.request("/api/v1/artifacts");
  }

  reclaimArtifacts(dryRun = false): Promise<Record<string, unknown>> {
    return this.request("/api/v1/artifacts/reclaim", "POST", { dry_run: dryRun });
  }

  deployments(): Promise<{ deployments: DeploymentItem[]; reservations: Array<Record<string, unknown>> }> {
    return this.request("/api/v1/deployments");
  }

  previewDeployment(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request("/api/v1/deployments/preview", "POST", payload);
  }

  createDeployment(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request("/api/v1/deployments", "POST", payload);
  }

  updateDeployment(deploymentId: string, payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/deployments/${encodeURIComponent(deploymentId)}`, "PUT", payload);
  }

  startDeployment(
    deploymentId: string,
    dryRun = false,
    queueIfBlocked = false
  ): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/deployments/${encodeURIComponent(deploymentId)}/start`, "POST", {
      dry_run: dryRun,
      queue_if_blocked: queueIfBlocked,
    });
  }

  restartDeployment(deploymentId: string, drain = true, dryRun = false): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/deployments/${encodeURIComponent(deploymentId)}/restart`, "POST", {
      drain,
      dry_run: dryRun,
    });
  }

  cloneDeployment(
    deploymentId: string,
    alias?: string,
    listenPort?: number
  ): Promise<{ deployment: DeploymentItem }> {
    return this.request(`/api/v1/deployments/${encodeURIComponent(deploymentId)}/clone`, "POST", {
      ...(alias ? { alias } : {}),
      ...(listenPort !== undefined ? { listen_port: listenPort } : {}),
    });
  }

  deploymentLogs(deploymentId: string, lines = 100): Promise<{ deployment_id: string; units: string[]; redacted: boolean; logs: string }> {
    return this.request(`/api/v1/deployments/${encodeURIComponent(deploymentId)}/logs?lines=${lines}`);
  }

  stopDeployment(deploymentId: string, drain = true): Promise<Record<string, unknown>> {
    const suffix = drain ? "drain" : "stop";
    return this.request(`/api/v1/deployments/${encodeURIComponent(deploymentId)}/${suffix}`, "POST", {});
  }

  rollbackDeployment(deploymentId: string, revision?: number): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/deployments/${encodeURIComponent(deploymentId)}/rollback`, "POST", {
      ...(revision !== undefined ? { revision } : {}),
    });
  }

  deleteDeployment(deploymentId: string): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/deployments/${encodeURIComponent(deploymentId)}`, "DELETE");
  }

  adoptLegacyRadiance(dryRun = false): Promise<Record<string, unknown>> {
    return this.request("/api/v1/deployments/adopt-radiance", "POST", { dry_run: dryRun });
  }

  schedulingResources(): Promise<{
    devices: InventoryDevice[];
    total_ram_bytes: number | null;
    available_ram_bytes: number | null;
    reservations: Array<Record<string, unknown>>;
    sleep_inhibition: Record<string, unknown>;
  }> {
    return this.request("/api/v1/scheduling/resources");
  }

  schedules(): Promise<{ schedules: ScheduleItem[] }> {
    return this.request("/api/v1/schedules");
  }

  saveSchedule(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request("/api/v1/schedules", "POST", payload);
  }

  deleteSchedule(scheduleId: string): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/schedules/${encodeURIComponent(scheduleId)}`, "DELETE");
  }

  operations(activeOnly = false): Promise<{ operations: OperationItem[] }> {
    return this.request(`/api/v1/operations${activeOnly ? "?active=1" : ""}`);
  }

  cancelOperation(operationId: string): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/operations/${encodeURIComponent(operationId)}/cancel`, "POST", {});
  }

  operationLogs(operationId: string): Promise<{ operation_id: string; redacted: boolean; logs: string }> {
    return this.request(`/api/v1/operations/${encodeURIComponent(operationId)}/logs`);
  }

  aimeeStatus(): Promise<AimeeStatusResponse> {
    return this.request("/api/v1/aimee");
  }

  updateAimeeEnrollment(payload: {
    mode: "local" | "remote";
    endpoint_host: string;
    endpoint_port: number;
    profile_dir?: string;
    status?: string;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/aimee/enrollment", "POST", payload);
  }

  controlAimeeService(action: "start" | "stop" | "restart", dryRun = false): Promise<Record<string, unknown>> {
    return this.request("/api/v1/aimee/service", "POST", { action, dry_run: dryRun });
  }

  modelCompatibility(modelId: string): Promise<{ model_id: string; compatibility: Record<string, unknown> }> {
    return this.request(`/api/v1/models/${encodeURIComponent(modelId)}/compatibility`);
  }

  sleepInhibitStatus(): Promise<Record<string, unknown>> {
    return this.request("/api/v1/scheduling/sleep-inhibit");
  }

  planHeterogeneousAmd(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request("/api/v1/hardware/heterogeneous-amd/plan", "POST", payload);
  }

  evaluateHeterogeneousAmdGate(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.request("/api/v1/hardware/heterogeneous-amd/gate", "POST", payload);
  }

  gatewayRoutes(): Promise<{ routes: Array<Record<string, unknown>> }> {
    return this.request("/api/v1/gateway/routes");
  }

  testGatewayEndpoint(payload: {
    deployment_id: string;
    use_direct?: boolean;
    prompt?: string;
    persona?: string;
    role?: string;
    project?: string;
    workspace?: string;
    cwd?: string;
    max_tokens?: number;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/gateway/test", "POST", payload);
  }

  deploymentHealth(deploymentId: string): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/deployments/${encodeURIComponent(deploymentId)}/health`);
  }

  reconcileSchedules(dryRun = false): Promise<Record<string, unknown>> {
    return this.request("/api/v1/scheduling/reconcile", "POST", { dry_run: dryRun });
  }

  enrollAimee(payload: {
    mode: "local" | "remote";
    endpoint_host: string;
    endpoint_port: number;
    profile_dir?: string;
    invitation_token?: string;
    dry_run?: boolean;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/aimee/enroll", "POST", payload);
  }

  recommendEngine(payload: {
    model_id: string;
    device_pool?: string[];
    preference?: "throughput" | "latency" | "efficiency" | "long_context";
    manual_override_engine?: string;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/recommendations/engine", "POST", payload);
  }

  benchmarkDetail(filename: string): Promise<Record<string, unknown>> {
    return this.request(`/api/v1/benchmarks/${encodeURIComponent(filename)}`);
  }

  recordBenchmark(payload: {
    engine: string;
    model_id: string;
    hardware_arch?: string;
    profile?: string;
    aimee_native_enabled?: boolean;
    measured?: boolean;
    metrics: Record<string, unknown>;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/benchmarks/record", "POST", payload);
  }

  discoverModels(
    query: string,
    limit = 12,
    hfToken?: string
  ): Promise<{ query: string; count: number; results: Array<Record<string, unknown>> }> {
    const headers: Record<string, string> = {};
    if (hfToken) {
      headers["X-HF-Token"] = hfToken;
    }
    const qs = new URLSearchParams({ q: query, limit: String(limit) });
    return this.request(`/api/v1/models/discover?${qs.toString()}`, "GET", undefined, headers);
  }

  retryOperation(opId: string, payload: Record<string, unknown> = {}): Promise<{ operation: OperationItem }> {
    return this.request(`/api/v1/operations/${encodeURIComponent(opId)}/retry`, "POST", payload);
  }

  runBenchmark(payload: {
    engine: string;
    model_id: string;
    profile?: string;
    hardware_arch?: string;
    repeats?: number;
    concurrency?: number;
    max_tokens?: number;
    gpu_power_caps?: Record<string, number>;
    dry_run?: boolean;
    force?: boolean;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/benchmarks/run", "POST", payload);
  }

  auditEvents(): Promise<{ events: Array<Record<string, unknown>> }> {
    return this.request("/api/v1/audit");
  }

  // Host inventory, diagnostics, network, power, tuples, profiles, benchmarks
  inventory(): Promise<InventoryResponse> {
    return this.request("/api/v1/inventory");
  }

  diagnostics(): Promise<Record<string, unknown>> {
    return this.request("/api/v1/diagnostics");
  }

  diagnosticsExport(): Promise<Record<string, unknown>> {
    return this.request("/api/v1/diagnostics?export=1");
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
      dry_run: dryRun,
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

  setGpuPowerCaps(
    caps: Record<string, number>,
    options?: { persist?: boolean; dry_run?: boolean }
  ): Promise<Record<string, unknown>> {
    return this.request("/api/v1/power/gpu-cap", "POST", {
      action: "set",
      caps,
      persist: Boolean(options?.persist),
      dry_run: Boolean(options?.dry_run),
    });
  }

  restoreGpuPowerCaps(options?: {
    targets?: string[];
    use_hardware_default?: boolean;
    persist?: boolean;
    dry_run?: boolean;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/power/gpu-cap", "POST", {
      action: "restore",
      ...(options?.targets ? { targets: options.targets } : {}),
      use_hardware_default: Boolean(options?.use_hardware_default),
      persist: Boolean(options?.persist),
      dry_run: Boolean(options?.dry_run),
    });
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

  benchmarks(): Promise<{
    benchmarks: Array<Record<string, unknown>>;
    managed_benchmarks?: Array<Record<string, unknown>>;
  }> {
    return this.request("/api/v1/benchmarks");
  }
}

export const api = new SmoothLLMApiClient();
