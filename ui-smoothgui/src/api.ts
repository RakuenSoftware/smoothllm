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

export interface ModelEntry {
  id: string;
  name: string;
  source: string;
  format: string;
  size_bytes: number;
  size_human: string;
  path: string;
  paths: string[];
  incomplete: boolean;
}

export interface EngineArtifact {
  id: string;
  engine: string;
  category: string;
  path: string;
  size_bytes: number;
  size_human: string;
  description: string;
  safe_to_clean: boolean;
}

export interface StorageSummaryResponse {
  models: {
    model_count: number;
    total_human: string;
    prunable_count: number;
    prunable_human: string;
    models: ModelEntry[];
  };
  engines: {
    artifact_count: number;
    total_human: string;
    running_engines: string[];
    artifacts: EngineArtifact[];
  };
  summary: {
    model_count: number;
    models_human: string;
    prunable_model_junk_human: string;
    engine_artifact_count: number;
    engine_artifacts_human: string;
    quick_reclaimable_human: string;
  };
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

  storage(extraDirs: string[] = []): Promise<StorageSummaryResponse> {
    const qs = extraDirs.length ? `?${extraDirs.map((d) => `dir=${encodeURIComponent(d)}`).join("&")}` : "";
    return this.request(`/api/v1/storage${qs}`);
  }

  cleanStorage(payload: {
    action: "prune" | "clean_engines" | "remove_model";
    query?: string;
    engines?: string[];
    categories?: string[];
    extra_dirs?: string[];
    force?: boolean;
    dry_run?: boolean;
  }): Promise<Record<string, unknown>> {
    return this.request("/api/v1/storage/clean", "POST", payload);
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
