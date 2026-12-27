import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { after, before, describe, it } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const ROOT = path.resolve(import.meta.dirname, "..");

let vite;

before(async () => {
  vite = await createServer({
    root: ROOT,
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, watch: null },
    appType: "custom",
    logLevel: "silent",
  });
});

after(async () => {
  if (vite) {
    await vite.close();
  }
});

describe("AimeeNativeCheckbox (ADR-0007)", () => {
  const SUPPORTED_MODELS = [
    "gemma4-e2b",
    "gemma4-e4b",
    "gemma4-12b",
    "gemma4-26b",
    "qwen3-8-27b",
    "qwen4-35b-a3b",
    "muse-glimmer-1.5-30b",
    "nemochonk-nano-95b",
    "inkling-2-mini",
  ];

  it("defaults to checked ON for all 9 canonical supported models with Advanced disclosure", async () => {
    const { AimeeNativeCheckbox } = await vite.ssrLoadModule("/src/components/AimeeNativeCheckbox.tsx");
    for (const adapterId of SUPPORTED_MODELS) {
      const tier = adapterId === "qwen4-35b-a3b" ? "physically_qualified" : "software_verified";
      const html = renderToStaticMarkup(
        React.createElement(AimeeNativeCheckbox, {
          supported: true,
          adapterId,
          qualificationTier: tier,
          policy: { enabled: true },
          onChange: () => {},
        })
      );
      assert.match(html, /type="checkbox"[^>]*checked=""/, `checkbox must be checked for ${adapterId}`);
      assert.doesNotMatch(html, /type="checkbox"[^>]*disabled/, `checkbox must be enabled for ${adapterId}`);
      assert.ok(html.includes(adapterId), `adapter badge missing for ${adapterId}`);
      assert.ok(html.includes(tier), `qualification tier badge missing for ${adapterId}`);
      assert.ok(html.includes("Advanced Aimee Native options"), "Advanced disclosure missing");
      assert.ok(html.includes("Memory Store (--store)"), "Advanced store option missing");
      assert.ok(html.includes("--ingest-conversations"), "Advanced :8001 conversation ingest option missing");
    }
  });

  it("allows clean opt-out and hides Advanced overrides when unchecked", async () => {
    const { AimeeNativeCheckbox } = await vite.ssrLoadModule("/src/components/AimeeNativeCheckbox.tsx");
    const html = renderToStaticMarkup(
      React.createElement(AimeeNativeCheckbox, {
        supported: true,
        adapterId: "gemma4-12b",
        policy: { enabled: false },
        onChange: () => {},
      })
    );
    assert.doesNotMatch(html, /checked=""/, "checkbox must be unchecked when opted out");
    assert.ok(!html.includes("Advanced Aimee Native options"), "Advanced options must stay hidden when opted out");
  });

  it("disables checkbox with plain-language reason on unsupported models", async () => {
    const { AimeeNativeCheckbox } = await vite.ssrLoadModule("/src/components/AimeeNativeCheckbox.tsx");
    const html = renderToStaticMarkup(
      React.createElement(AimeeNativeCheckbox, {
        supported: false,
        adapterId: null,
        policy: { enabled: true },
        onChange: () => {},
      })
    );
    assert.match(html, /disabled=""/, "checkbox must be disabled on unsupported models");
    assert.doesNotMatch(html, /checked=""/, "checkbox must not be checked on unsupported models");
    assert.ok(
      html.includes("Gemma4 E2B/E4B/12B/26B, Qwen 3.8 27B, Qwen4 35B A3B, Muse Glimmer 1.5 30B, NemoChonk Nano 95B, and Inkling 2 Mini"),
      "plain-language unsupported explanation missing"
    );
  });
});

describe("ResourceMeter & LogViewer accessibility contracts (ADR-0005)", () => {
  it("renders accessible meter semantics and never fabricates zero for unknown telemetry", async () => {
    const { ResourceMeter } = await vite.ssrLoadModule("/src/components/ResourceMeter.tsx");
    const knownHtml = renderToStaticMarkup(
      React.createElement(ResourceMeter, {
        label: "0000:c3:00.0 (amd · gfx1100)",
        totalBytes: 24 * 1024 ** 3,
        usedBytes: 8 * 1024 ** 3,
        reservedBytes: 4 * 1024 ** 3,
      })
    );
    assert.ok(knownHtml.includes('role="meter"'));
    assert.ok(knownHtml.includes("Observed: 8.0 GiB"));
    assert.ok(knownHtml.includes("Reserved: 4.0 GiB"));
    assert.ok(knownHtml.includes("Free: 12.0 GiB"));

    const unknownUsedHtml = renderToStaticMarkup(
      React.createElement(ResourceMeter, {
        label: "0000:03:00.0 (amd · gfx906)",
        totalBytes: 16 * 1024 ** 3,
        usedBytes: null,
        reservedBytes: 2 * 1024 ** 3,
      })
    );
    assert.ok(unknownUsedHtml.includes("Observed: unknown"), "null usedBytes must display unknown, not 0.0 GiB");
    assert.ok(unknownUsedHtml.includes("Free: unknown"), "freeBytes must stay unknown when usedBytes is null");

    const unknownTotalHtml = renderToStaticMarkup(
      React.createElement(ResourceMeter, {
        label: "0000:04:00.0 (amd)",
        totalBytes: null,
        usedBytes: null,
      })
    );
    assert.ok(unknownTotalHtml.includes("Telemetry unavailable (unknown capacity)"));
  });

  it("renders LogViewer redaction notice and filterable controls", async () => {
    const { LogViewer } = await vite.ssrLoadModule("/src/components/LogViewer.tsx");
    const html = renderToStaticMarkup(
      React.createElement(LogViewer, {
        title: "Operation op-123 (live SSE)",
        logs: "line 1\nline 2",
        redacted: true,
        onRefresh: () => {},
      })
    );
    assert.ok(html.includes("Secrets redacted"));
    assert.ok(html.includes('aria-label="Filter log lines"'));
    assert.ok(html.includes("Pause"));
    assert.ok(html.includes("Copy"));
    assert.ok(html.includes("line 1"));
  });

  it("wires Escape close, landmark region, and focus restoration in OperationCenterDrawer", async () => {
    const { OperationCenterDrawer } = await vite.ssrLoadModule("/src/components/OperationCenterDrawer.tsx");
    const html = renderToStaticMarkup(
      React.createElement(OperationCenterDrawer, {
        open: true,
        onToggle: () => {},
        operations: [],
        mutationsEnabled: false,
        onRefresh: () => {},
      })
    );
    assert.ok(html.includes('role="region"'));
    assert.ok(html.includes('aria-label="Operation Center"'));

    const drawerSrc = fs.readFileSync(path.join(ROOT, "src/components/OperationCenterDrawer.tsx"), "utf-8");
    assert.ok(drawerSrc.includes('ev.key === "Escape"'), "OperationCenterDrawer must close on Escape");
    assert.ok(drawerSrc.includes("returnFocusRef"), "OperationCenterDrawer must support focus restoration");
  });
});

describe("Stale-sample annotations and read-only mutation guards (ADR-0001 / ADR-0005)", () => {
  it("formats stale, fresh, and loading poll statuses consistently", async () => {
    const { formatPollStatus } = await vite.ssrLoadModule("/src/hooks/usePolledResource.ts");
    const ts = new Date("2026-12-17T12:00:00Z");

    const staleMsg = formatPollStatus(
      { stale: true, error: "HTTP 503", lastUpdated: ts, loading: false },
      "Cooperative planner"
    );
    assert.ok(staleMsg.startsWith("Stale sample (HTTP 503)"), `unexpected stale status: ${staleMsg}`);
    assert.ok(staleMsg.includes("last updated"), "stale status should preserve previous timestamp");

    const freshMsg = formatPollStatus(
      { stale: false, error: null, lastUpdated: ts, loading: false },
      "Cooperative planner"
    );
    assert.ok(freshMsg.includes("Cooperative planner · Updated "));

    const loadingMsg = formatPollStatus({ stale: false, error: null, lastUpdated: null, loading: true });
    assert.equal(loadingMsg, "Loading...");
  });

  it("enforces read-only disabled Cancel buttons in OperationCenterDrawer", async () => {
    const { OperationCenterDrawer } = await vite.ssrLoadModule("/src/components/OperationCenterDrawer.tsx");
    const ops = [
      {
        id: "op-running",
        kind: "model_prepare",
        target_id: "mod-1",
        state: "running",
        progress_pct: 40,
        progress_message: "Converting weights",
        error_code: null,
        error_summary: null,
        started_at: "2026-12-17T12:00:00Z",
        updated_at: "2026-12-17T12:00:05Z",
        finished_at: null,
      },
    ];
    const roHtml = renderToStaticMarkup(
      React.createElement(OperationCenterDrawer, {
        open: true,
        onToggle: () => {},
        operations: ops,
        mutationsEnabled: false,
        onRefresh: () => {},
      })
    );
    assert.match(roHtml, /disabled=""[^>]*>Cancel<\/button>/, "Cancel must be disabled when mutationsEnabled=false");

    const rwHtml = renderToStaticMarkup(
      React.createElement(OperationCenterDrawer, {
        open: true,
        onToggle: () => {},
        operations: ops,
        mutationsEnabled: true,
        onRefresh: () => {},
      })
    );
    assert.doesNotMatch(rwHtml, /disabled=""[^>]*>Cancel<\/button>/, "Cancel must be enabled when mutationsEnabled=true");
  });

  it("renders read-only mutation guards across ApiAccessPage and ModelsPage", async () => {
    const { ToastProvider } = await import("@rakuensoftware/smoothgui");
    const { ApiAccessPage } = await vite.ssrLoadModule("/src/pages/ApiAccessPage.tsx");
    const { ModelsPage } = await vite.ssrLoadModule("/src/pages/ModelsPage.tsx");

    const apiHtml = renderToStaticMarkup(
      React.createElement(ToastProvider, null, React.createElement(ApiAccessPage, { mutationsEnabled: false }))
    );
    assert.ok(apiHtml.includes("X-Aimee-Project"), "X-Aimee-Project input missing");
    assert.ok(apiHtml.includes("X-Aimee-Workspace"), "X-Aimee-Workspace input missing");
    assert.ok(apiHtml.includes("X-Aimee-Cwd"), "X-Aimee-Cwd input missing");
    assert.match(apiHtml, /disabled=""[^>]*>Generate Token<\/button>/);

    const modelsHtml = renderToStaticMarkup(
      React.createElement(ToastProvider, null, React.createElement(ModelsPage, { mutationsEnabled: false }))
    );
    assert.match(modelsHtml, /disabled=""[^>]*>Reclaim Unused Artifacts<\/button>/);
    const modelsSrc = fs.readFileSync(path.join(ROOT, "src/pages/ModelsPage.tsx"), "utf-8");
    assert.ok(modelsSrc.includes("Preview RAD"), "ModelsPage must expose Radiance disk/staging preview");
    assert.ok(!modelsSrc.includes("Preview Strata"), "ModelsPage must not expose Strata by default");

    const { SchedulingPage } = await vite.ssrLoadModule("/src/pages/SchedulingPage.tsx");
    const schedHtml = renderToStaticMarkup(
      React.createElement(ToastProvider, null, React.createElement(SchedulingPage, { mutationsEnabled: false }))
    );
    assert.ok(schedHtml.includes("Active, Queued"), "SchedulingPage must display Active, Queued & Prioritized Deployments");
    assert.match(schedHtml, /disabled=""[^>]*>Save Schedule<\/button>/);
    const schedSrc = fs.readFileSync(path.join(ROOT, "src/pages/SchedulingPage.tsx"), "utf-8");
    assert.ok(schedSrc.includes("toggleScheduleEnabled"), "SchedulingPage must support enabling/disabling schedules");
    assert.ok(schedSrc.includes("Drain &amp; Release") || schedSrc.includes("Drain & Release"), "SchedulingPage must expose Drain & Release action");
  });
});

describe("API client CSRF & Aimee context header contract (ADR-0001 / ADR-0007)", () => {
  it("attaches X-SmoothLLM-CSRF on mutating calls and sends Aimee context fields to /api/v1/gateway/test", async () => {
    const { SmoothLLMApiClient } = await vite.ssrLoadModule("/src/api.ts");
    const calls = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = async (url, init) => {
      calls.push({ url: String(url), init });
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, forwarded_headers: ["X-Aimee-Project", "X-Aimee-Workspace", "X-Aimee-Cwd"] }),
      };
    };
    try {
      const client = new SmoothLLMApiClient();
      client.setCsrfToken("csrf-secret-123");
      await client.health();
      await client.testGatewayEndpoint({
        deployment_id: "dep-1",
        prompt: "Reply OK",
        persona: "engineer",
        role: "operator",
        project: "smoothllm",
        workspace: "main",
        cwd: "/var/lib/smoothllm",
      });
      assert.equal(calls.length, 2);
      assert.equal(calls[0].init.method, "GET");
      assert.equal(calls[0].init.headers["X-SmoothLLM-CSRF"], undefined);

      assert.equal(calls[1].url, "/api/v1/gateway/test");
      assert.equal(calls[1].init.method, "POST");
      assert.equal(calls[1].init.headers["X-SmoothLLM-CSRF"], "csrf-secret-123");
      const sentBody = JSON.parse(calls[1].init.body);
      assert.equal(sentBody.project, "smoothllm");
      assert.equal(sentBody.workspace, "main");
      assert.equal(sentBody.cwd, "/var/lib/smoothllm");
    } finally {
      globalThis.fetch = origFetch;
    }
  });
});

describe("Dirty-form preservation, stale status coverage, and CSS alignment (ADR-0005)", () => {
  it("wires formatPollStatus across every polled SmoothGUI page and avoids duplicated :root tokens", () => {
    const pagesDir = path.join(ROOT, "src/pages");
    const pageFiles = fs.readdirSync(pagesDir).filter((f) => f.endsWith(".tsx"));
    assert.ok(pageFiles.length >= 10, "expected modular feature pages under src/pages/");

    for (const file of pageFiles) {
      const src = fs.readFileSync(path.join(pagesDir, file), "utf-8");
      if (src.includes("usePolledResource")) {
        assert.ok(src.includes("formatPollStatus"), `${file} must wire formatPollStatus for stale-sample indication`);
      }
      // Guard against useEffect([state.data]) overwriting user form drafts on background polls
      assert.doesNotMatch(
        src,
        /useEffect\s*\([\s\S]{0,200}set[A-Z]\w*\([\s\S]{0,200}\[\s*state\.data\s*\]/,
        `${file} must not reset form draft state on every background poll`
      );
    }

    const css = fs.readFileSync(path.join(ROOT, "src/smoothgui.css"), "utf-8");
    assert.doesNotMatch(css, /:root\s*\{/, "smoothgui.css must not duplicate :root theme tokens");
    assert.ok(css.includes("@media (max-width: 768px)"), "smoothgui.css must include mobile responsive sidebar rules");
  });
});

describe("Diagnostics export, Scheduling edit/priority, Benchmark metrics, and Dashboard links (M2-M7)", () => {
  it("wires redacted diagnostics export, partial failure isolation, inline priority/schedule edit, and matched benchmark metrics", () => {
    const sysSrc = fs.readFileSync(path.join(ROOT, "src/pages/SystemPages.tsx"), "utf-8");
    assert.ok(sysSrc.includes("Promise.allSettled"), "DiagnosticsPage must isolate partial API failures");
    assert.ok(sysSrc.includes("diagnosticsExport"), "DiagnosticsPage must wire redacted diagnostics export");
    assert.ok(sysSrc.includes("Export Redacted Diagnostics"), "DiagnosticsPage must expose export button");
    assert.ok(sysSrc.includes("<ErrorBoundary"), "DiagnosticsPage must wrap tabs in ErrorBoundary");

    const schedSrc = fs.readFileSync(path.join(ROOT, "src/pages/SchedulingPage.tsx"), "utf-8");
    assert.ok(schedSrc.includes("beginEditSchedule"), "SchedulingPage must allow editing existing schedules");
    assert.ok(schedSrc.includes("adjustPriority"), "SchedulingPage must allow inline priority adjustments");

    const benchSrc = fs.readFileSync(path.join(ROOT, "src/pages/BenchmarksPage.tsx"), "utf-8");
    assert.ok(benchSrc.includes("runRepeats"), "BenchmarksPage must expose repeats parameter");
    assert.ok(benchSrc.includes("runConcurrency"), "BenchmarksPage must expose concurrency parameter");
    assert.ok(benchSrc.includes("ttft_p95_ms"), "BenchmarksPage must display TTFT p50/p95/p99");
    assert.ok(benchSrc.includes("tok_per_joule"), "BenchmarksPage must display energy tok/J");

    const dashSrc = fs.readFileSync(path.join(ROOT, "src/pages/DashboardPage.tsx"), "utf-8");
    assert.ok(dashSrc.includes("Promise.allSettled"), "DashboardPage must degrade gracefully on partial failure");
    assert.ok(dashSrc.includes('to="/deployments"'), "DashboardPage must provide direct resolution links");
    assert.ok(dashSrc.includes('to="/aimee"'), "DashboardPage must link to Aimee enrollment");
  });
});
