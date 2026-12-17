#!/usr/bin/env node
/**
 * Repeatable headless Chromium CDP visual, responsive, accessibility, and
 * dirty-form smoke suite for SmoothGUI (ADR-0005 / M0-GUI-AUDIT §3).
 *
 * Uses 100% synthetic fixture responses (RFC 5737 TEST-NET addresses and
 * locally administered MACs — zero real host data).
 *
 * Usage:
 *   node tests/visual_smoke.mjs [--save-baselines <dir>]
 */

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";

const UI_ROOT = path.resolve(import.meta.dirname, "..");
const DIST_DIR = path.join(UI_ROOT, "dist");

let saveBaselinesDir = null;
for (let i = 2; i < process.argv.length; i += 1) {
  if (process.argv[i] === "--save-baselines" && process.argv[i + 1]) {
    saveBaselinesDir = path.resolve(process.argv[i + 1]);
    i += 1;
  }
}

if (!fs.existsSync(path.join(DIST_DIR, "index.html"))) {
  console.error("ERROR: ui-smoothgui/dist/index.html not found. Run `npm run build` first.");
  process.exit(1);
}

const CHROMIUM_CANDIDATES = [
  process.env.CHROMIUM_BIN,
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
  "/usr/bin/google-chrome",
].filter(Boolean);
const CHROMIUM_BIN = CHROMIUM_CANDIDATES.find((p) => fs.existsSync(p));
if (!CHROMIUM_BIN) {
  console.error("ERROR: No headless Chromium binary found.");
  process.exit(1);
}

// 100% synthetic fixture payloads matching ui-smoothgui/src/api.ts
// (RFC 5737 TEST-NET 192.0.2.x, locally administered MAC 02:00:00:00:xx:xx)
const SYNTHETIC_FIXTURES = {
  "/api/v1/health": {
    status: "ok",
    service: "smoothllm-admin",
    version: "0.1.0.dev0",
    mutations_enabled: true,
    auth_required: false,
  },
  "/api/v1/auth/me": {
    authenticated: true,
    username: "fixture-operator",
    role: "admin",
    auth_method: "session",
    csrf_token: "fixture-csrf-token",
    must_change_password: false,
    auth_required: false,
    mutations_enabled: true,
  },
  "/api/v1/auth/tokens": {
    tokens: [
      {
        id: "tok-fixture-1",
        name: "ci-automation",
        actor: "fixture-operator",
        created_at: "2026-12-17T12:00:00Z",
        last_used_at: "2026-12-17T12:10:00Z",
        revoked_at: null,
        active: true,
      },
    ],
  },
  "/api/v1/operations": {
    operations: [
      {
        id: "op-fixture-1",
        kind: "model_prepare",
        target_id: "mod-qwen4-35b",
        state: "succeeded",
        progress_current: 100,
        progress_total: 100,
        progress_message: "Prepared RAD artifact (synthetic fixture)",
        error_code: "",
        error_summary: "",
        log_path: "/var/lib/smoothllm/logs/op-fixture-1.log",
        started_at: "2026-12-17T11:55:00Z",
        updated_at: "2026-12-17T11:58:00Z",
        finished_at: "2026-12-17T11:58:00Z",
      },
    ],
  },
  "/api/v1/profiles": {
    active_profile: "smoothllm-performance",
    profiles: [
      { name: "smoothllm-general", path: "/usr/lib/tuned/profiles/smoothllm-general", summary: "General inference", include: "throughput-performance", source_dir: "/usr/lib/tuned/profiles" },
      { name: "smoothllm-performance", path: "/usr/lib/tuned/profiles/smoothllm-performance", summary: "Performance inference", include: "throughput-performance", source_dir: "/usr/lib/tuned/profiles" },
      { name: "smoothllm-efficiency", path: "/usr/lib/tuned/profiles/smoothllm-efficiency", summary: "Efficiency inference", include: "balanced", source_dir: "/usr/lib/tuned/profiles" },
    ],
  },
  "/api/v1/radiance": {
    binary_present: true,
    binary_path: "/usr/bin/radiance",
    config_path: "/etc/smoothllm/radiance.yaml",
    service_active: true,
    service_state: "active",
    parsed: { "kv-cache-dtype": "q8_0", "max-num-seqs": 6, "max-model-len": 131072, tp: 2 },
  },
  "/api/v1/power": {
    wol_enabled: true,
    sleep_daemon_active: true,
    dpm_policy: "compute_auto",
    config: { idle_timeout_s: 1800, drain_timeout_s: 60, watched_tcp_ports: [8080, 8180] },
    gpus: [
      { pci_bdf: "0000:c3:00.0", arch: "gfx1100", dpm_mode: "auto", power_profile: "5 COMPUTE", temp_c: 44, power_w: 38.2 },
      { pci_bdf: "0000:c4:00.0", arch: "gfx1100", dpm_mode: "auto", power_profile: "5 COMPUTE", temp_c: 42, power_w: 36.1 },
    ],
  },
  "/api/v1/network": {
    schema_version: 1,
    interfaces: [
      {
        interface: "enp1s0",
        mac: "02:00:00:00:01:01",
        operstate: "up",
        carrier: true,
        speed_mbps: 10000,
        duplex: "full",
        driver: "ixgbe",
        mode: "static",
        addresses: [{ family: "inet", address: "192.0.2.10/24", local: "192.0.2.10", prefixlen: 24 }],
        gateway: "192.0.2.1",
        metric: 100,
        static_config: { file: "/etc/systemd/network/10-enp1s0.network", address: "192.0.2.10/24", gateway: "192.0.2.1", dns: ["192.0.2.53"], metric: 100 },
      },
    ],
    default_routes: [],
  },
  "/api/v1/inventory": {
    total_ram_bytes: 256 * 1024 ** 3,
    available_ram_bytes: 210 * 1024 ** 3,
    devices: [
      {
        device_id: "0000:c3:00.0",
        vendor: "amd",
        pci_vendor_id: "1002",
        pci_device_id: "744c",
        arch: "gfx1100",
        numa_node: 0,
        total_vram_bytes: 24 * 1024 ** 3,
        used_vram_bytes: 11 * 1024 ** 3,
        free_vram_bytes: 13 * 1024 ** 3,
      },
      {
        device_id: "0000:c4:00.0",
        vendor: "amd",
        pci_vendor_id: "1002",
        pci_device_id: "744c",
        arch: "gfx1100",
        numa_node: 0,
        total_vram_bytes: 24 * 1024 ** 3,
        used_vram_bytes: 10 * 1024 ** 3,
        free_vram_bytes: 14 * 1024 ** 3,
      },
      {
        device_id: "0000:03:00.0",
        vendor: "amd",
        pci_vendor_id: "1002",
        pci_device_id: "66a1",
        arch: "gfx906",
        numa_node: 0,
        total_vram_bytes: 32 * 1024 ** 3,
        used_vram_bytes: 4 * 1024 ** 3,
        free_vram_bytes: 28 * 1024 ** 3,
      },
    ],
  },
  "/api/v1/scheduling/resources": {
    devices: [
      {
        device_id: "0000:c3:00.0",
        vendor: "amd",
        pci_vendor_id: "1002",
        pci_device_id: "744c",
        arch: "gfx1100",
        numa_node: 0,
        total_vram_bytes: 24 * 1024 ** 3,
        used_vram_bytes: 11 * 1024 ** 3,
        reserved_vram_bytes: 8 * 1024 ** 3,
        free_vram_bytes: 13 * 1024 ** 3,
        available_for_admission_bytes: 5 * 1024 ** 3,
      },
      {
        device_id: "0000:c4:00.0",
        vendor: "amd",
        pci_vendor_id: "1002",
        pci_device_id: "744c",
        arch: "gfx1100",
        numa_node: 0,
        total_vram_bytes: 24 * 1024 ** 3,
        used_vram_bytes: 10 * 1024 ** 3,
        reserved_vram_bytes: 8 * 1024 ** 3,
        free_vram_bytes: 14 * 1024 ** 3,
        available_for_admission_bytes: 6 * 1024 ** 3,
      },
    ],
    reservations: [],
  },
  "/api/v1/scheduling/sleep-inhibit": {
    inhibited: false,
    reasons: [],
    stop_order: ["smoothllm-aimee-native@dep-qwen4.service", "smoothllm-deploy@dep-qwen4.service"],
    restore_on_wake: ["smoothllm-deploy@dep-qwen4.service", "smoothllm-aimee-native@dep-qwen4.service"],
  },
  "/api/v1/models": {
    models: [
      {
        id: "mod-qwen4-35b",
        name: "Qwen4-35B-A3B-Q8",
        source_uri: "hf://Qwen/Qwen4-35B-A3B-GGUF",
        revision: "main",
        license: "Apache-2.0",
        architecture: "qwen4",
        metadata: { num_hidden_layers: 48, hidden_size: 4096, num_local_experts: 128 },
        aimee_native_adapter_id: "qwen4-35b-a3b",
        local_path: "/var/lib/smoothllm/models/qwen4-35b.gguf",
        size_bytes: 36 * 1024 ** 3,
        created_at: "2026-12-17T11:00:00Z",
        updated_at: "2026-12-17T11:00:00Z",
      },
    ],
  },
  "/api/v1/artifacts": { artifacts: [] },
  "/api/v1/deployments": {
    deployments: [
      {
        id: "dep-qwen4",
        alias: "qwen4-coder",
        model_id: "mod-qwen4-35b",
        artifact_id: null,
        engine: "radiance",
        engine_version: "2.10.1",
        config: {
          max_tokens_per_seq: 131072,
          max_num_seqs: 6,
          kv_cache_dtype: "q8_0",
          listen_port: 8080,
          aimee_native: { enabled: true, store: "all", native_tools: true },
        },
        device_pool: ["0000:c3:00.0", "0000:c4:00.0"],
        priority: 10,
        startup_policy: "startup",
        wake_policy: "restore_on_wake",
        desired_state: "running",
        mutex_group: "",
        revision: 3,
        created_at: "2026-12-17T11:30:00Z",
        updated_at: "2026-12-17T11:55:00Z",
        runtime: {
          systemd_unit: "smoothllm-deploy@dep-qwen4.service",
          pid: 4201,
          actual_vram_bytes: 21 * 1024 ** 3,
          actual_ram_bytes: 2 * 1024 ** 3,
          readiness: "ready",
          health_checked_at: "2026-12-17T12:00:00Z",
          aimee_native_unit: "smoothllm-aimee-native@dep-qwen4.service",
          aimee_native_health: "healthy",
          last_error: "",
          updated_at: "2026-12-17T12:00:00Z",
        },
        revisions: [{ revision: 3, created_at: "2026-12-17T11:55:00Z", actor: "fixture-operator" }],
      },
    ],
  },
  "/api/v1/engines": {
    engines: [
      {
        engine_id: "llamacpp",
        installation: { installed: true, binary_path: "/usr/bin/llama-server", version: "v1.2.0", backends: ["cpu", "vulkan", "hip"], plugins: {} },
        capabilities: { highest_tier: "physically_qualified", entries: [], supported_options: ["kv_cache_dtype"], aimee_native_subcommand: "serve-llamacpp" },
      },
      {
        engine_id: "radiance",
        installation: { installed: true, binary_path: "/usr/bin/radiance", version: "2.10.1", backends: ["hip"], plugins: { kernels: ["libr3d.so", "libv20.so"] } },
        capabilities: { highest_tier: "physically_qualified", entries: [], supported_options: ["kv_cache_dtype", "tp"], aimee_native_subcommand: "serve-radiance" },
      },
      {
        engine_id: "strata",
        installation: { installed: true, binary_path: "/usr/bin/strata-control", version: "v0.2.33", backends: ["hip-rx7900"], plugins: {} },
        capabilities: { highest_tier: "package_built", entries: [], supported_options: ["kv_cache_dtype"], aimee_native_subcommand: "serve-strata" },
      },
    ],
  },
  "/api/v1/aimee": {
    schema_version: 1,
    cli: { installed: true, binary_path: "/usr/bin/aimee", version: "aimee 1.2.2" },
    native_launcher: { installed: true, binary_path: "/usr/bin/aimee-native", version: "aimee-native 2c1a756" },
    local_server: { unit: "smoothllm-aimee-server.service", active_state: "active", active: true, mtls_port: 8743, web_port: 8443 },
    enrollment: {
      mode: "local",
      endpoint_host: "127.0.0.1",
      endpoint_port: 8743,
      profile_dir: "/var/lib/smoothllm/aimee-client",
      status: "enrolled",
      last_verified_at: "2026-12-17T12:00:00Z",
    },
    mtls_profile: { enrolled: true, secure: true, issues: [] },
    fail_closed_warning: null,
    supported_models: [
      { adapter_id: "gemma4-e2b", display_name: "Gemma4 E2B", family: "gemma4", architecture_summary: "Attention + shared KV", is_hybrid_deltanet: false, recommended_prefix_cache_mib: 1024, checkpoint_slots: 0, estimated_slot_snapshot_bytes: 134217728, default_qualification_tier: "package_built", is_moe: false },
      { adapter_id: "gemma4-e4b", display_name: "Gemma4 E4B", family: "gemma4", architecture_summary: "Attention + shared KV", is_hybrid_deltanet: false, recommended_prefix_cache_mib: 1024, checkpoint_slots: 0, estimated_slot_snapshot_bytes: 268435456, default_qualification_tier: "package_built", is_moe: false },
      { adapter_id: "gemma4-12b", display_name: "Gemma4 12B", family: "gemma4", architecture_summary: "Sliding + global Attention", is_hybrid_deltanet: false, recommended_prefix_cache_mib: 2048, checkpoint_slots: 0, estimated_slot_snapshot_bytes: 536870912, default_qualification_tier: "package_built", is_moe: false },
      { adapter_id: "gemma4-26b", display_name: "Gemma4 26B A4B", family: "gemma4", architecture_summary: "MoE Attention", is_hybrid_deltanet: false, recommended_prefix_cache_mib: 2048, checkpoint_slots: 0, estimated_slot_snapshot_bytes: 536870912, default_qualification_tier: "package_built", is_moe: true },
      { adapter_id: "qwen3-8-27b", display_name: "Qwen 3.8 27B", family: "qwen", architecture_summary: "Hybrid Attention + Gated DeltaNet", is_hybrid_deltanet: true, recommended_prefix_cache_mib: 3072, checkpoint_slots: 32, estimated_slot_snapshot_bytes: 805306368, default_qualification_tier: "package_built", is_moe: false },
      { adapter_id: "qwen4-35b-a3b", display_name: "Qwen4 35B A3B", family: "qwen", architecture_summary: "Hybrid MoE Attention + Gated DeltaNet + PLE", is_hybrid_deltanet: true, recommended_prefix_cache_mib: 4096, checkpoint_slots: 32, estimated_slot_snapshot_bytes: 1073741824, default_qualification_tier: "physically_qualified", is_moe: true },
    ],
    active_bridges: [
      { deployment_id: "dep-qwen4", alias: "qwen4-coder", engine: "radiance", unit: "smoothllm-aimee-native@dep-qwen4.service", health: "healthy" },
    ],
  },
  "/api/v1/gateway/routes": {
    routes: [
      {
        deployment_id: "dep-qwen4",
        alias: "qwen4-coder",
        engine: "radiance",
        direct_url: "http://127.0.0.1:8080/v1",
        aimee_native_url: "http://127.0.0.1:8180/v1",
        active_url: "http://127.0.0.1:8180/v1",
        routed_via_aimee_native: true,
        readiness: "ready",
      },
    ],
  },
  "/api/v1/topology": {
    schema_version: 1,
    numa: { nodes: 1, policy: "NPS1" },
    pcie_devices: [
      { bdf: "0000:c3:00.0", name: "AMD RX 7900 XTX (Fixture)", current_link: "16.0 GT/s x16", max_link: "16.0 GT/s x16", degraded: false },
      { bdf: "0000:c4:00.0", name: "AMD RX 7900 XTX (Fixture)", current_link: "16.0 GT/s x16", max_link: "16.0 GT/s x16", degraded: false },
    ],
    nvme_devices: [],
  },
  "/api/v1/schedules": { schedules: [] },
  "/api/v1/benchmarks": { benchmarks: [] },
  "/api/v1/tuples": { tuples: [] },
  "/api/v1/diagnostics": { ok: true },
  "/api/v1/apt": { forbidden_blocked: true },
  "/api/v1/rollback": { lkg_available: true },
  "/api/v1/audit": { events: [] },
};

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
};

function startFixtureServer() {
  return new Promise((resolve, reject) => {
    const server = http.createServer((req, res) => {
      const url = new URL(req.url || "/", "http://127.0.0.1");
      if (url.pathname === "/api/v1/events") {
        res.writeHead(200, {
          "Content-Type": "text/event-stream",
          "Cache-Control": "no-cache",
          "X-Accel-Buffering": "no",
        });
        res.write(`event: snapshot\ndata: ${JSON.stringify(SYNTHETIC_FIXTURES["/api/v1/operations"])}\n\n`);
        res.end();
        return;
      }
      if (url.pathname.startsWith("/api/v1/")) {
        const body = SYNTHETIC_FIXTURES[url.pathname] ?? { ok: true };
        res.writeHead(200, { "Content-Type": "application/json; charset=utf-8" });
        res.end(JSON.stringify(body));
        return;
      }
      let filePath = path.join(DIST_DIR, url.pathname === "/" ? "index.html" : url.pathname.replace(/^\/+/, ""));
      if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
        filePath = path.join(DIST_DIR, "index.html");
      }
      const ext = path.extname(filePath);
      res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream" });
      fs.createReadStream(filePath).pipe(res);
    });
    server.on("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({ server, port: addr.port });
    });
  });
}

class CDPClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.nextId = 1;
    this.pending = new Map();
    this.events = [];
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(String(ev.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message));
        else resolve(msg.result);
      } else if (msg.method) {
        this.events.push(msg);
      }
    });
  }

  ready() {
    return new Promise((resolve, reject) => {
      this.ws.addEventListener("open", () => resolve());
      this.ws.addEventListener("error", (err) => reject(err));
    });
  }

  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async eval(expression) {
    const res = await this.send("Runtime.evaluate", {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (res.exceptionDetails) {
      throw new Error(`Page eval error: ${JSON.stringify(res.exceptionDetails)}`);
    }
    return res.result?.value;
  }

  close() {
    this.ws.close();
  }
}

async function waitForDevTools(port) {
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/json/list`);
      if (r.ok) {
        const list = await r.json();
        const page = list.find((t) => t.type === "page" && t.webSocketDebuggerUrl);
        if (page) return page.webSocketDebuggerUrl;
      }
    } catch {
      // Retry until ready
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error("Timed out waiting for Chromium DevTools target");
}

async function main() {
  const { server, port } = await startFixtureServer();
  const cdpPort = 9222 + Math.floor(Math.random() * 500);
  const chrome = spawn(
    CHROMIUM_BIN,
    [
      "--headless=new",
      "--no-sandbox",
      "--disable-gpu",
      "--disable-dev-shm-usage",
      `--remote-debugging-port=${cdpPort}`,
      "about:blank",
    ],
    { stdio: "ignore" }
  );

  let cdp = null;
  try {
    const wsUrl = await waitForDevTools(cdpPort);
    cdp = new CDPClient(wsUrl);
    await cdp.ready();
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");

    const exceptions = [];
    const scenarios = [
      { name: "desktop-light-dashboard", route: "/dashboard", theme: "light", width: 1440, height: 900, maxSidebar: 260, minSidebar: 200 },
      { name: "desktop-dark-dashboard", route: "/dashboard", theme: "dark", width: 1440, height: 900, maxSidebar: 260, minSidebar: 200 },
      { name: "desktop-light-deployments", route: "/deployments", theme: "light", width: 1440, height: 900, maxSidebar: 260, minSidebar: 200 },
      { name: "desktop-dark-hardware", route: "/hardware", theme: "dark", width: 1440, height: 900, maxSidebar: 260, minSidebar: 200 },
      { name: "desktop-light-aimee", route: "/aimee", theme: "light", width: 1440, height: 900, maxSidebar: 260, minSidebar: 200 },
      { name: "desktop-light-api-access", route: "/api-access", theme: "light", width: 1440, height: 900, maxSidebar: 260, minSidebar: 200 },
      { name: "mobile-light-dashboard", route: "/dashboard", theme: "light", width: 390, height: 844, maxSidebar: 64, minSidebar: 40 },
      { name: "mobile-dark-deployments", route: "/deployments", theme: "dark", width: 390, height: 844, maxSidebar: 64, minSidebar: 40 },
    ];

    if (saveBaselinesDir) {
      fs.mkdirSync(saveBaselinesDir, { recursive: true });
    }

    for (const sc of scenarios) {
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width: sc.width,
        height: sc.height,
        deviceScaleFactor: 1,
        mobile: sc.width <= 768,
      });
      await cdp.send("Page.navigate", { url: `http://127.0.0.1:${port}${sc.route}` });
      await new Promise((r) => setTimeout(r, 700));
      await cdp.eval(`
        localStorage.setItem('sg_theme', ${JSON.stringify(sc.theme)});
        document.documentElement.setAttribute('data-theme', ${JSON.stringify(sc.theme)});
        true;
      `);
      await new Promise((r) => setTimeout(r, 300));

      const metrics = await cdp.eval(`(() => {
        const sidebar = document.querySelector('.sidebar');
        const heading = document.querySelector('h1, h2, .sg-page-title');
        const errBanner = document.querySelector('.sg-banner.error');
        return {
          sidebarWidth: sidebar ? Math.round(sidebar.getBoundingClientRect().width) : 0,
          headingText: heading ? heading.textContent.trim() : '',
          errBannerText: errBanner ? errBanner.textContent.trim() : '',
          bodyLength: document.body.innerText.trim().length,
          theme: document.documentElement.getAttribute('data-theme'),
        };
      })()`);

      assert.equal(metrics.errBannerText, "", `${sc.name}: unexpected error banner: ${metrics.errBannerText}`);
      assert.ok(metrics.bodyLength > 40, `${sc.name}: rendered body too short`);
      assert.ok(metrics.headingText.length > 0, `${sc.name}: missing PageHeader heading`);
      assert.equal(metrics.theme, sc.theme, `${sc.name}: theme mismatch`);
      assert.ok(
        metrics.sidebarWidth >= sc.minSidebar && metrics.sidebarWidth <= sc.maxSidebar,
        `${sc.name}: unexpected sidebar width ${metrics.sidebarWidth}px (expected ${sc.minSidebar}-${sc.maxSidebar}px)`
      );

      if (saveBaselinesDir) {
        const shot = await cdp.send("Page.captureScreenshot", { format: "png" });
        const outFile = path.join(saveBaselinesDir, `smoothllm-ui-${sc.name}.png`);
        fs.writeFileSync(outFile, Buffer.from(shot.data, "base64"));
      }
      console.log(`PASS ${sc.name} (${sc.width}x${sc.height} ${sc.theme}, sidebar=${metrics.sidebarWidth}px, title="${metrics.headingText}")`);
    }

    // Interactive check 1: Keyboard Escape closes Operation Center Drawer and restores focus
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1440,
      height: 900,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await cdp.send("Page.navigate", { url: `http://127.0.0.1:${port}/dashboard` });
    await new Promise((r) => setTimeout(r, 600));
    await cdp.eval(`(() => {
      const btn = document.querySelector('[data-testid="ops-trigger"] button');
      if (!btn) throw new Error('Operations trigger button not found');
      btn.focus();
      btn.click();
      return true;
    })()`);
    await new Promise((r) => setTimeout(r, 250));
    const drawerVisible = await cdp.eval(`Boolean(document.querySelector('[aria-label="Operation Center"]'))`);
    assert.equal(drawerVisible, true, "Operation Center drawer did not open");

    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
    await new Promise((r) => setTimeout(r, 250));

    const afterEscape = await cdp.eval(`(() => {
      const btn = document.querySelector('[data-testid="ops-trigger"] button');
      return {
        focusRestored: document.activeElement === btn,
      };
    })()`);
    assert.equal(afterEscape.focusRestored, true, "Focus did not restore to Operations button after Escape");
    console.log("PASS keyboard-escape-focus-restoration (Operation Center Drawer)");

    // Interactive check 2: Dirty-form preservation across background poll on /models
    await cdp.send("Page.navigate", { url: `http://127.0.0.1:${port}/models` });
    await new Promise((r) => setTimeout(r, 600));
    await cdp.eval(`(() => {
      const input = document.querySelector('input[type="text"], input:not([type])');
      if (!input) throw new Error('No text input found on /models');
      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
      setter.call(input, 'unsaved-user-draft-value');
      input.dispatchEvent(new Event('input', { bubbles: true }));
      return input.value;
    })()`);
    await new Promise((r) => setTimeout(r, 1500));
    const preserved = await cdp.eval(`(() => {
      const input = document.querySelector('input[type="text"], input:not([type])');
      return input ? input.value : '';
    })()`);
    assert.equal(preserved, "unsaved-user-draft-value", "Dirty form input was overwritten during polling");
    console.log("PASS dirty-form-preservation (/models)");

    for (const ev of cdp.events) {
      if (ev.method === "Runtime.exceptionThrown") {
        exceptions.push(ev.params);
      }
    }
    assert.equal(exceptions.length, 0, `Uncaught page exceptions: ${JSON.stringify(exceptions)}`);
    console.log("ALL VISUAL, RESPONSIVE, ACCESSIBILITY, AND DIRTY-FORM CHECKS PASSED (0 exceptions).");
  } finally {
    if (cdp) cdp.close();
    chrome.kill("SIGTERM");
    server.close();
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
