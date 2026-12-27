(() => {
  const shellEl = document.getElementById("app-shell");
  const sidebarToggle = document.getElementById("sidebar-toggle");
  const navButtons = Array.from(document.querySelectorAll("#sidebar-nav .nav-item"));
  const topbarHost = document.getElementById("topbar-host");
  const sidebarFooter = document.getElementById("sidebar-footer");
  const mutationBadge = document.getElementById("mutation-badge");
  const tokenInput = document.getElementById("token-input");
  const themeToggle = document.getElementById("theme-toggle");
  const refreshBtn = document.getElementById("refresh-btn");
  const pageRoot = document.getElementById("page-root");
  const toastStack = document.getElementById("toast-stack");

  tokenInput.value = sessionStorage.getItem("smoothllm_admin_token") || "";

  // Theme management (matches @rakuensoftware/smoothgui ThemeToggle)
  function applyTheme(theme) {
    if (theme === "light" || theme === "dark") {
      document.documentElement.setAttribute("data-theme", theme);
      localStorage.setItem("smoothllm_theme", theme);
    } else {
      document.documentElement.removeAttribute("data-theme");
      localStorage.removeItem("smoothllm_theme");
    }
    const isDark =
      theme === "dark" ||
      (!theme && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    themeToggle.textContent = isDark ? "☀ Light" : "☾ Dark";
  }
  applyTheme(localStorage.getItem("smoothllm_theme") || "");
  themeToggle.addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme");
    const isDark =
      cur === "dark" ||
      (!cur && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    applyTheme(isDark ? "light" : "dark");
  });

  // Sidebar collapse state
  if (localStorage.getItem("smoothllm_sidebar_collapsed") === "1") {
    shellEl.classList.add("collapsed");
  }
  sidebarToggle.addEventListener("click", () => {
    shellEl.classList.toggle("collapsed");
    localStorage.setItem(
      "smoothllm_sidebar_collapsed",
      shellEl.classList.contains("collapsed") ? "1" : "0"
    );
  });

  // State
  const state = {
    route: (window.location.hash.replace(/^#\/?/, "") || "dashboard"),
    health: null,
    diag: null,
    topo: null,
    network: null,
    smoothinfer: null,
    radiance: null,
    power: null,
    tuples: null,
    rec: null,
    rb: null,
    rbPlan: null,
    profs: null,
    benches: null,
    tupleResult: null,
    benchDetail: null,
    selectedIface: null,
  };

  function toast(message, kind = "info") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    toastStack.appendChild(el);
    setTimeout(() => el.remove(), 4500);
  }

  function esc(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtGiB(bytes) {
    if (bytes == null || Number.isNaN(Number(bytes))) return "—";
    return `${(Number(bytes) / (1024 ** 3)).toFixed(1)} GiB`;
  }

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    Object.entries(attrs).forEach(([k, v]) => {
      if (k === "className") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k === "html") node.innerHTML = v;
      else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (v !== null && v !== undefined) node.setAttribute(k, String(v));
    });
    (Array.isArray(children) ? children : [children]).forEach((c) => {
      if (c === null || c === undefined) return;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return node;
  }

  function pageHeader(title, subtitle, actions = [], count = null) {
    const row = el("div", { className: "sg-page-title__row" }, [
      el("h1", { className: "sg-page-title__heading", text: title }),
      count !== null ? el("span", { className: "sg-page-title__count", text: String(count) }) : null,
      actions.length ? el("div", { className: "sg-page-title__actions" }, actions) : null,
    ]);
    return el("div", { className: "sg-page-title" }, [
      row,
      subtitle ? el("div", { className: "sg-page-title__status", text: subtitle }) : null,
    ]);
  }

  function kpiStrip(items) {
    return el(
      "div",
      { className: "cards" },
      items.map((it) =>
        el("div", { className: "card" }, [
          el("div", { className: "card-label", text: it.label }),
          el("div", { className: `card-value ${it.tone || ""}`, text: String(it.value) }),
          it.detail ? el("div", { className: "card-detail", text: it.detail }) : null,
        ])
      )
    );
  }

  function badge(text, tone = "") {
    return el("span", { className: `badge ${tone}`, text });
  }

  function kvList(rows) {
    return el(
      "div",
      {},
      rows.map(([label, value, mono]) =>
        el("div", { className: "sg-key-value" }, [
          el("span", { className: "sg-key-value__label", text: label }),
          el("span", {
            className: `sg-key-value__value${mono ? " sg-key-value__value--mono" : ""}`,
            text: value == null || value === "" ? "—" : String(value),
          }),
        ])
      )
    );
  }

  function dataTable(headers, rows) {
    const thead = el(
      "thead",
      {},
      el("tr", {}, headers.map((h) => el("th", { text: h })))
    );
    const tbody = el(
      "tbody",
      {},
      rows.length
        ? rows.map((r) =>
            el(
              "tr",
              {},
              r.map((cell) => {
                if (cell && typeof cell === "object" && cell.nodeType) return el("td", {}, cell);
                if (cell && typeof cell === "object" && "mono" in cell) {
                  return el("td", { className: "mono", text: String(cell.mono ?? "—") });
                }
                return el("td", { text: cell == null ? "—" : String(cell) });
              })
            )
          )
        : [el("tr", {}, el("td", { colspan: headers.length, text: "No items found." }))]
    );
    return el("table", { className: "data-table" }, [thead, tbody]);
  }

  function makeField(label, inputEl, help = "") {
    return el("label", { className: "sg-field" }, [
      el("span", { className: "sg-field__label", text: label }),
      inputEl,
      help ? el("span", { className: "sg-field__help", text: help }) : null,
    ]);
  }

  function makeSwitch(label, checked, disabled, onToggle) {
    const track = el("button", {
      type: "button",
      role: "switch",
      className: "sg-switch__track",
      "aria-checked": checked ? "true" : "false",
      ...(disabled ? { disabled: "" } : {}),
    }, el("span", { className: "sg-switch__thumb" }));
    track.addEventListener("click", () => {
      const next = track.getAttribute("aria-checked") !== "true";
      track.setAttribute("aria-checked", next ? "true" : "false");
      onToggle(next, track);
    });
    return el("div", { className: "sg-switch" }, [track, el("span", { text: label })]);
  }

  function jsonDisclosure(summaryText, payload) {
    return el("details", { className: "sg-disclosure" }, [
      el("summary", { text: summaryText }),
      el("pre", { className: "code-block", text: JSON.stringify(payload, null, 2) }),
    ]);
  }

  async function apiRequest(path, method = "GET", body = null) {
    const headers = {};
    const token = tokenInput.value.trim();
    if (token) {
      sessionStorage.setItem("smoothllm_admin_token", token);
      headers["Authorization"] = `Bearer ${token}`;
    }
    const opts = { method, headers };
    if (body !== null) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  const apiGet = (p) => apiRequest(p, "GET");

  function setRoute(route) {
    state.route = route;
    window.location.hash = `#/${route}`;
    navButtons.forEach((btn) => btn.classList.toggle("active", btn.dataset.route === route));
    render();
  }

  navButtons.forEach((btn) => {
    btn.addEventListener("click", () => setRoute(btn.dataset.route));
  });
  window.addEventListener("hashchange", () => {
    const next = window.location.hash.replace(/^#\/?/, "") || "dashboard";
    if (next !== state.route) {
      state.route = next;
      navButtons.forEach((btn) => btn.classList.toggle("active", btn.dataset.route === next));
      render();
    }
  });

  // ---- Page Renderers ----

  function renderDashboard() {
    const d = state.diag || {};
    const rad = state.radiance || {};
    const pwr = state.power || {};
    const net = state.network || {};
    const gpus = (d.gpus && d.gpus.drm_devices) || [];
    const totalVram = gpus.reduce((a, g) => a + (g.vram_total_bytes || 0), 0);
    const usedVram = gpus.reduce((a, g) => a + (g.vram_used_bytes || 0), 0);
    const radSvc = rad.service || {};
    const sleepDaemon = pwr.sleep_daemon || {};
    const pwrCfg = pwr.config || {};
    const idleMin = Math.max(1, Math.round((pwrCfg.idle_timeout_s || 900) / 60));

    const frag = document.createDocumentFragment();
    frag.appendChild(
      pageHeader(
        "Dashboard",
        `${d.os?.pretty_name || "SmoothLLM"} · Kernel ${d.kernel?.release || "?"} · ${d.cpu?.model_name || ""}`
      )
    );

    frag.appendChild(
      kpiStrip([
        {
          label: "Radiance Inference",
          value: radSvc.active ? "Active" : (radSvc.active_state || "Inactive"),
          tone: radSvc.active ? "healthy" : "degraded",
          detail: rad.config?.model_name
            ? `${rad.config.model_name} · ${rad.config["kv-cache-dtype"] || "?"}@${rad.config["max-num-seqs"] || "?"} · TP ${rad.config.tp || "?"}`
            : (rad.installed ? "Installed" : "Not installed"),
        },
        {
          label: "Compute GPUs",
          value: `${gpus.length} GPU${gpus.length === 1 ? "" : "s"}`,
          tone: gpus.length > 0 ? "healthy" : "",
          detail: totalVram ? `${fmtGiB(usedVram)} / ${fmtGiB(totalVram)} VRAM` : "No DRM VRAM reported",
        },
        {
          label: "Idle Auto-Sleep",
          value: sleepDaemon.active ? `${idleMin} min` : "Off",
          tone: sleepDaemon.active ? "healthy" : "degraded",
          detail: `WoL: ${pwr.wol_ready ? `armed (${(pwr.wol_armed_interfaces || []).join(", ")})` : "not armed"}`,
        },
        {
          label: "Network Interfaces",
          value: `${(net.interfaces || []).filter((i) => i.operstate === "up").length} / ${(net.interfaces || []).length} Up`,
          tone: "healthy",
          detail: (net.interfaces || [])
            .map((i) => `${i.interface} (${i.mode})`)
            .join(" · ") || "No wired NICs",
        },
      ])
    );

    const two = el("div", { className: "two-col" }, [
      el("div", { className: "sg-panel" }, [
        el("h3", { text: "Host Overview" }),
        kvList([
          ["OS", d.os?.pretty_name],
          ["Kernel", d.kernel?.release, true],
          ["CPU", `${d.cpu?.model_name || "?"} (${d.cpu?.logical_cpus || "?"} threads)`],
          ["Memory", `${fmtGiB((d.memory?.mem_total_kib || 0) * 1024)} total`],
          ["Load Average (1m / 5m / 15m)", d.load ? `${d.load.load_1m} / ${d.load.load_5m} / ${d.load.load_15m}` : "—", true],
          ["Active TuneD Profile", state.profs?.active_profile || "none", true],
        ]),
      ]),
      el("div", { className: "sg-panel" }, [
        el("h3", { text: "Quick Controls" }),
        kvList([
          ["Radiance Service", `${radSvc.active_state || "unknown"} (${radSvc.enabled_state || "unknown"})`, true],
          ["Sleep Daemon", `${sleepDaemon.active_state || "unknown"} (${sleepDaemon.enabled_state || "unknown"})`, true],
          ["Smoothinfer Runtime", state.smoothinfer?.installed ? `${state.smoothinfer.version || "installed"} (${(state.smoothinfer.backends || []).join(", ")})` : "not installed", true],
          ["Smoothinfer Service", state.smoothinfer?.service?.active ? "active" : (state.smoothinfer?.service?.active_state || "inactive"), true],
          ["Pre-Sleep Stop List", (pwrCfg.stop_services_before_sleep || []).join(", ") || "none", true],
          ["Sleep Eligible Now", pwr.sleep_eligibility?.eligible ? "Yes" : `No (${(pwr.sleep_eligibility?.blockers || []).length} blocker(s))`],
        ]),
        el("div", { className: "btn-row", style: "margin-top: 14px;" }, [
          el("button", { className: "btn sm primary", type: "button", text: "Manage Radiance", onClick: () => setRoute("radiance") }),
          el("button", { className: "btn sm", type: "button", text: "Configure Network", onClick: () => setRoute("network") }),
          el("button", { className: "btn sm", type: "button", text: "Power & Sleep Policy", onClick: () => setRoute("power") }),
        ]),
      ]),
    ]);
    frag.appendChild(two);

    if (gpus.length) {
      const gpuSection = el("div", { className: "section" }, [
        el("div", { className: "section-header" }, el("h2", { text: "GPUs" })),
        dataTable(
          ["Card", "Driver", "PCI Slot", "VRAM Used", "VRAM Total"],
          gpus.map((g) => [
            { mono: g.card },
            g.driver || "—",
            { mono: g.pci_slot || g.pci_address || "—" },
            fmtGiB(g.vram_used_bytes),
            fmtGiB(g.vram_total_bytes),
          ])
        ),
      ]);
      frag.appendChild(gpuSection);
    }

    return frag;
  }

  function renderRadiance() {
    const rad = state.radiance || {};
    const svc = rad.service || {};
    const cfg = rad.config || {};
    const mut = Boolean(state.health?.mutations_enabled);
    const frag = document.createDocumentFragment();

    const svcActions = mut
      ? ["start", "restart", "stop"].map((act) =>
          el("button", {
            type: "button",
            className: `btn sm ${act === "stop" ? "danger" : act === "restart" ? "primary" : ""}`,
            text: `${act[0].toUpperCase()}${act.slice(1)}`,
            onClick: async () => {
              try {
                await apiRequest("/api/v1/radiance/service", "POST", { action: act });
                toast(`radiance.service: ${act} succeeded`, "ok");
                await loadAll();
              } catch (err) {
                toast(`Radiance ${act} failed: ${err.message}`, "danger");
              }
            },
          })
        )
      : [];

    frag.appendChild(
      pageHeader(
        "Radiance Inference Server",
        `${rad.config_path || "/etc/smoothllm/radiance.yaml"} · Binary: ${rad.installed ? rad.binary_path : "not installed"}`,
        svcActions
      )
    );

    frag.appendChild(
      kpiStrip([
        { label: "Service State", value: svc.active ? "Active" : (svc.active_state || "Unknown"), tone: svc.active ? "healthy" : "degraded", detail: `${svc.unit || "radiance.service"} (${svc.enabled_state || "?"})` },
        { label: "Model", value: cfg.model_name || "—", detail: cfg.model || "No model configured" },
        { label: "KV Cache / Slots", value: `${cfg["kv-cache-dtype"] || "—"} @ ${cfg["max-num-seqs"] || "—"}`, detail: `Tensor Parallel: ${cfg.tp ?? "—"}` },
        { label: "Context Length", value: cfg["max-model-len"] ? `${Math.round(Number(cfg["max-model-len"]) / 1024)}K` : "—", detail: cfg["max-model-len"] ? `${cfg["max-model-len"]} tokens` : "" },
      ])
    );

    if (!mut) {
      frag.appendChild(el("div", { className: "sg-notice warn", text: "Read-only mode: start smoothllm-admin with --allow-mutations to edit Radiance configuration or control radiance.service." }));
    }

    const kvSel = el("select", { ...(mut ? {} : { disabled: "" }) },
      ["i8", "bf16", "f16", "fp8", "q8_0", "f32"].map((dt) => el("option", { value: dt, text: dt }))
    );
    if (cfg["kv-cache-dtype"]) kvSel.value = String(cfg["kv-cache-dtype"]);

    const slotsIn = el("input", { type: "number", min: "1", value: String(cfg["max-num-seqs"] ?? 8), ...(mut ? {} : { disabled: "" }) });
    const lenIn = el("input", { type: "number", min: "1", value: String(cfg["max-model-len"] ?? 131072), ...(mut ? {} : { disabled: "" }) });
    const tpIn = el("input", { type: "number", min: "1", value: String(cfg.tp ?? 2), ...(mut ? {} : { disabled: "" }) });
    let restartOnSave = true;

    const form = el("form", { className: "sg-panel" }, [
      el("h3", { text: "Inference Configuration" }),
      el("div", { className: "form-grid" }, [
        makeField("KV Cache Dtype", kvSel, "Quantization format for KV cache"),
        makeField("Concurrent Slots (max-num-seqs)", slotsIn, "Parallel request slots"),
        makeField("Max Context Length (max-model-len)", lenIn, "Maximum tokens per sequence"),
        makeField("Tensor Parallel (tp)", tpIn, "Number of GPUs"),
      ]),
      el("div", { className: "btn-row", style: "margin-bottom: 14px;" }, [
        makeSwitch("Restart radiance.service after saving", restartOnSave, !mut, (v) => { restartOnSave = v; }),
      ]),
      el("div", { className: "btn-row" }, [
        el("button", { type: "submit", className: "btn primary", text: "Save & Apply", ...(mut ? {} : { disabled: "" }) }),
        el("button", {
          type: "button",
          className: "btn",
          text: "Validate (Dry-Run)",
          ...(mut ? {} : { disabled: "" }),
          onClick: async () => {
            try {
              const res = await apiRequest("/api/v1/radiance/configure", "POST", {
                kv_cache_dtype: kvSel.value,
                max_num_seqs: Number(slotsIn.value),
                max_model_len: Number(lenIn.value),
                tp: Number(tpIn.value),
                restart: restartOnSave,
                dry_run: true,
              });
              toast(`Validation passed (${res.validation?.checked_with_binary ? "radiance --check" : "static"})`, "ok");
            } catch (err) {
              toast(`Validation failed: ${err.message}`, "danger");
            }
          },
        }),
      ]),
    ]);
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await apiRequest("/api/v1/radiance/configure", "POST", {
          kv_cache_dtype: kvSel.value,
          max_num_seqs: Number(slotsIn.value),
          max_model_len: Number(lenIn.value),
          tp: Number(tpIn.value),
          restart: restartOnSave,
        });
        toast("Saved Radiance configuration", "ok");
        await loadAll();
      } catch (err) {
        toast(`Failed to save Radiance config: ${err.message}`, "danger");
      }
    });
    frag.appendChild(form);

    const yamlArea = el("textarea", { ...(mut ? {} : { disabled: "" }) });
    yamlArea.value = rad.raw_yaml || "";
    const rawPanel = el("div", { className: "sg-panel" }, [
      el("h3", { text: "Raw radiance.yaml Editor" }),
      makeField("YAML Contents", yamlArea, "Validated via radiance --check before writing."),
      el("div", { className: "btn-row", style: "margin-top: 12px;" }, [
        el("button", {
          type: "button",
          className: "btn primary",
          text: "Save Raw YAML",
          ...(mut ? {} : { disabled: "" }),
          onClick: async () => {
            try {
              await apiRequest("/api/v1/radiance/configure", "POST", {
                raw_yaml: yamlArea.value,
                restart: restartOnSave,
              });
              toast("Saved raw radiance.yaml", "ok");
              await loadAll();
            } catch (err) {
              toast(`Raw YAML failed: ${err.message}`, "danger");
            }
          },
        }),
      ]),
    ]);
    frag.appendChild(rawPanel);
    frag.appendChild(jsonDisclosure("Inspect raw Radiance JSON", rad));
    return frag;
  }

  function renderNetwork() {
    const net = state.network || {};
    const ifaces = net.interfaces || [];
    const mut = Boolean(state.health?.mutations_enabled);
    const frag = document.createDocumentFragment();

    frag.appendChild(
      pageHeader(
        "Network",
        "Physical wired Ethernet interfaces managed by systemd-networkd",
        [],
        `${ifaces.length} interface${ifaces.length === 1 ? "" : "s"}`
      )
    );

    frag.appendChild(
      dataTable(
        ["Interface", "Status", "Mode", "IPv4 Address", "Gateway", "Speed", "Driver", "MAC"],
        ifaces.map((n) => {
          const ipv4 = (n.addresses || []).filter((a) => a.family === "inet").map((a) => a.address).join(", ");
          return [
            { mono: n.interface },
            badge(n.operstate, n.operstate === "up" ? "ok" : "warn"),
            badge(n.mode.toUpperCase(), n.mode === "static" ? "info" : ""),
            { mono: ipv4 || "—" },
            { mono: n.gateway || n.static_config?.gateway || "—" },
            n.speed_mbps ? `${n.speed_mbps} Mbps` : "—",
            { mono: n.driver || "—" },
            { mono: n.mac || "—" },
          ];
        })
      )
    );

    if (!mut) {
      frag.appendChild(el("div", { className: "sg-notice warn", text: "Read-only mode: enable --allow-mutations to modify network configuration." }));
    }

    if (ifaces.length) {
      const selected = ifaces.find((i) => i.interface === state.selectedIface) || ifaces[0];
      state.selectedIface = selected.interface;
      const sc = selected.static_config || {};

      const ifaceSel = el("select", { ...(mut ? {} : { disabled: "" }) },
        ifaces.map((n) => el("option", { value: n.interface, text: `${n.interface} (${n.driver || "eth"} · ${n.mac})` }))
      );
      ifaceSel.value = selected.interface;
      ifaceSel.addEventListener("change", () => {
        state.selectedIface = ifaceSel.value;
        render();
      });

      const modeSel = el("select", { ...(mut ? {} : { disabled: "" }) }, [
        el("option", { value: "static", text: "Static IP" }),
        el("option", { value: "dhcp", text: "DHCP" }),
      ]);
      modeSel.value = selected.mode || "dhcp";

      const liveV4 = (selected.addresses || []).find((a) => a.family === "inet")?.address || "";
      const addrIn = el("input", { value: sc.address || liveV4, placeholder: "192.168.1.252/23", ...(mut ? {} : { disabled: "" }) });
      const gwIn = el("input", { value: sc.gateway || selected.gateway || "", placeholder: "192.168.1.1", ...(mut ? {} : { disabled: "" }) });
      const dnsIn = el("input", { value: (sc.dns || []).join(", "), placeholder: "192.168.1.1", ...(mut ? {} : { disabled: "" }) });
      const metricIn = el("input", { type: "number", min: "0", value: sc.metric != null ? String(sc.metric) : (selected.metric != null ? String(selected.metric) : "100"), ...(mut ? {} : { disabled: "" }) });

      const buildPayload = (dryRun) => ({
        interface: ifaceSel.value,
        mode: modeSel.value,
        ...(modeSel.value === "static"
          ? {
              address: addrIn.value.trim(),
              ...(gwIn.value.trim() ? { gateway: gwIn.value.trim() } : {}),
              ...(dnsIn.value.trim() ? { dns: dnsIn.value.trim() } : {}),
              ...(metricIn.value.trim() ? { metric: Number(metricIn.value) } : {}),
            }
          : {}),
        dry_run: dryRun,
      });

      const form = el("form", { className: "sg-panel" }, [
        el("h3", { text: `Configure ${selected.interface}` }),
        el("div", { className: "form-grid" }, [
          makeField("Interface", ifaceSel),
          makeField("Addressing Mode", modeSel),
          makeField("IPv4 Address (CIDR)", addrIn, "Required for Static IP"),
          makeField("Default Gateway", gwIn),
          makeField("DNS Servers", dnsIn, "Comma-separated"),
          makeField("Route Metric", metricIn, "Lower value = higher priority"),
        ]),
        el("div", { className: "btn-row" }, [
          el("button", { type: "submit", className: "btn primary", text: "Apply Network Config", ...(mut ? {} : { disabled: "" }) }),
          el("button", {
            type: "button",
            className: "btn",
            text: "Preview (Dry-Run)",
            ...(mut ? {} : { disabled: "" }),
            onClick: async () => {
              try {
                const res = await apiRequest("/api/v1/network/configure", "POST", buildPayload(true));
                toast(`Dry-run OK for ${res.interface} (${res.mode})`, "ok");
              } catch (err) {
                toast(`Dry-run failed: ${err.message}`, "danger");
              }
            },
          }),
        ]),
      ]);
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
          await apiRequest("/api/v1/network/configure", "POST", buildPayload(false));
          toast(`Configured ${ifaceSel.value} (${modeSel.value})`, "ok");
          await loadAll();
        } catch (err) {
          toast(`Network configure failed: ${err.message}`, "danger");
        }
      });
      frag.appendChild(form);
    }

    frag.appendChild(jsonDisclosure("Inspect raw Network JSON", net));
    return frag;
  }

  function renderPower() {
    const pwr = state.power || {};
    const cfg = pwr.config || {};
    const daemon = pwr.sleep_daemon || {};
    const elig = pwr.sleep_eligibility || {};
    const mut = Boolean(state.health?.mutations_enabled);
    const frag = document.createDocumentFragment();

    const headerActions = mut
      ? [
          el("button", {
            type: "button",
            className: "btn sm",
            text: "Arm Wake-on-LAN",
            onClick: async () => {
              try {
                await apiRequest("/api/v1/power/enable-wol", "POST", {});
                toast("Armed Wake-on-LAN on physical Ethernet NICs", "ok");
                await loadAll();
              } catch (err) {
                toast(`Failed to arm WoL: ${err.message}`, "danger");
              }
            },
          }),
        ]
      : [];

    frag.appendChild(
      pageHeader(
        "Power, Wake-on-LAN & Idle Auto-Sleep",
        "Automated S3 suspend with pre/post-sleep service hooks and WoL guardrails",
        headerActions
      )
    );

    const idleMin = Math.max(1, Math.round((cfg.idle_timeout_s ?? 900) / 60));
    frag.appendChild(
      kpiStrip([
        { label: "Idle Sleep Daemon", value: daemon.active ? "Running" : "Stopped", tone: daemon.active ? "healthy" : "degraded", detail: `${daemon.unit || "smoothllm-sleepd.service"} (${daemon.enabled_state || "?"})` },
        { label: "Idle Timeout", value: `${idleMin} min`, detail: `Poll every ${cfg.poll_interval_s ?? 30}s` },
        { label: "Wake-on-LAN", value: pwr.wol_ready ? "Armed" : "Not Armed", tone: pwr.wol_ready ? "healthy" : "critical", detail: (pwr.wol_armed_interfaces || []).join(", ") || "No NIC armed" },
        { label: "Sleep Eligibility", value: elig.eligible ? "Eligible" : "Blocked", tone: elig.eligible ? "healthy" : "", detail: (elig.blockers || [])[0] || "Host is currently idle" },
      ])
    );

    // Daemon toggle panel
    frag.appendChild(
      el("div", { className: "sg-panel" }, [
        el("h3", { text: "Idle Auto-Sleep Daemon" }),
        makeSwitch(
          `Enable smoothllm-sleepd.service (currently ${daemon.active_state || "unknown"})`,
          Boolean(daemon.enabled),
          !mut,
          async (next) => {
            try {
              await apiRequest("/api/v1/power/sleep-daemon", "POST", { enabled: next });
              toast(`Idle sleep daemon ${next ? "enabled" : "disabled"}`, "ok");
              await loadAll();
            } catch (err) {
              toast(`Failed to update sleep daemon: ${err.message}`, "danger");
              await loadAll();
            }
          }
        ),
      ])
    );

    // Policy form
    const timeoutMinIn = el("input", { type: "number", min: "1", step: "1", value: String(idleMin), ...(mut ? {} : { disabled: "" }) });
    const pollIn = el("input", { type: "number", min: "1", value: String(cfg.poll_interval_s ?? 30), ...(mut ? {} : { disabled: "" }) });
    const loadIn = el("input", { type: "number", step: "0.05", min: "0", value: String(cfg.max_load_per_core ?? 0.2), ...(mut ? {} : { disabled: "" }) });
    const gpuBusyIn = el("input", { type: "number", min: "0", max: "100", value: String(cfg.max_gpu_busy_percent ?? 5), ...(mut ? {} : { disabled: "" }) });
    const portsIn = el("input", { value: (cfg.watched_tcp_ports || [22, 8000, 8080, 11434]).join(", "), ...(mut ? {} : { disabled: "" }) });
    const stopSvcsIn = el("input", { value: (cfg.stop_services_before_sleep || ["radiance.service"]).join(", "), ...(mut ? {} : { disabled: "" }) });
    let ignoreVram = Boolean(cfg.ignore_vram_residency ?? true);
    let requireWol = Boolean(cfg.require_wol_armed ?? true);

    const form = el("form", { className: "sg-panel" }, [
      el("h3", { text: "Idle Auto-Sleep Policy (/etc/smoothllm/power.json)" }),
      el("div", { className: "form-grid" }, [
        makeField("Idle Timeout (min)", timeoutMinIn, "Minutes of continuous idle before S3 suspend"),
        makeField("Poll Interval (s)", pollIn, "How often the daemon checks activity"),
        makeField("Max Load / Core", loadIn, "1-min CPU load per logical core"),
        makeField("Max GPU Busy (%)", gpuBusyIn, "Blocks sleep above this compute %"),
        makeField("Watched TCP Ports", portsIn, "Active connections block sleep"),
        makeField("Stop Services Before Sleep", stopSvcsIn, "Stopped before S3 and restarted on wake"),
      ]),
      el("div", { className: "btn-row", style: "margin-bottom: 16px; gap: 20px;" }, [
        makeSwitch("Ignore VRAM residency", ignoreVram, !mut, (v) => { ignoreVram = v; }),
        makeSwitch("Require WoL armed before suspend", requireWol, !mut, (v) => { requireWol = v; }),
      ]),
      el("div", { className: "btn-row" }, [
        el("button", { type: "submit", className: "btn primary", text: "Save Power Policy", ...(mut ? {} : { disabled: "" }) }),
      ]),
    ]);
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const ports = portsIn.value.split(",").map((s) => Number(s.trim())).filter((n) => !Number.isNaN(n) && n > 0);
        const stopServices = stopSvcsIn.value.split(",").map((s) => s.trim()).filter(Boolean);
        await apiRequest("/api/v1/power/config", "POST", {
          idle_timeout_s: Math.max(60, Math.round(Number(timeoutMinIn.value) * 60)),
          poll_interval_s: Number(pollIn.value),
          max_load_per_core: Number(loadIn.value),
          max_gpu_busy_percent: Number(gpuBusyIn.value),
          watched_tcp_ports: ports,
          stop_services_before_sleep: stopServices,
          ignore_vram_residency: ignoreVram,
          require_wol_armed: requireWol,
        });
        toast(`Saved power policy (${timeoutMinIn.value} min idle timeout)`, "ok");
        await loadAll();
      } catch (err) {
        toast(`Failed to save power policy: ${err.message}`, "danger");
      }
    });
    frag.appendChild(form);

    // WoL NIC table
    frag.appendChild(
      el("div", { className: "section" }, [
        el("div", { className: "section-header" }, el("h2", { text: "Wake-on-LAN Interfaces" })),
        dataTable(
          ["Interface", "MAC Address", "Link", "WoL Mode", "Supports", "PCI Wakeup"],
          (pwr.interfaces || []).map((i) => [
            { mono: i.interface },
            { mono: i.mac },
            badge(i.operstate, i.operstate === "up" ? "ok" : "warn"),
            badge(i.wol_mode || "?", i.magic_packet_armed ? "ok" : "danger"),
            { mono: i.supports_wol || "—" },
            badge(i.pci_wakeup || "?", i.pci_wakeup === "enabled" ? "ok" : "warn"),
          ])
        ),
      ])
    );

    frag.appendChild(jsonDisclosure("Inspect raw Power JSON", pwr));
    return frag;
  }

  function renderHardware() {
    const d = state.diag || {};
    const gpus = (d.gpus && d.gpus.drm_devices) || [];
    const frag = document.createDocumentFragment();
    frag.appendChild(pageHeader("System & GPUs", `${d.os?.pretty_name || ""} · Kernel ${d.kernel?.release || ""}`));
    frag.appendChild(
      el("div", { className: "sg-panel" }, [
        el("h3", { text: "Host Specifications" }),
        kvList([
          ["Distribution", d.os?.pretty_name],
          ["Kernel Release", d.kernel?.release, true],
          ["CPU Model", d.cpu?.model_name],
          ["Logical CPUs", d.cpu?.logical_cpus],
          ["System Memory", fmtGiB((d.memory?.mem_total_kib || 0) * 1024)],
          ["Available Memory", fmtGiB((d.memory?.mem_available_kib || 0) * 1024)],
        ]),
      ])
    );
    frag.appendChild(
      el("div", { className: "section" }, [
        el("div", { className: "section-header" }, el("h2", { text: "DRM GPU Devices" })),
        dataTable(
          ["Card", "Driver", "Vendor / Device", "VRAM Used", "VRAM Total"],
          gpus.map((g) => [
            { mono: g.card },
            g.driver || "—",
            { mono: `${g.vendor || "?"}:${g.device || "?"}` },
            fmtGiB(g.vram_used_bytes),
            fmtGiB(g.vram_total_bytes),
          ])
        ),
      ])
    );
    frag.appendChild(jsonDisclosure("Inspect raw Diagnostics JSON", d));
    return frag;
  }

  function renderTopology() {
    const t = state.topo || {};
    const frag = document.createDocumentFragment();
    frag.appendChild(pageHeader("PCIe, NUMA & NVMe Topology", "Hardware interconnect health and storage locality"));
    frag.appendChild(
      el("div", { className: "section" }, [
        el("div", { className: "section-header" }, el("h2", { text: "GPU PCIe Links" })),
        dataTable(
          ["Card", "PCI Address", "Current Link", "Max Link", "NUMA Node", "Health"],
          (t.gpus || []).map((g) => [
            { mono: g.card || g.name || "—" },
            { mono: g.pci_address || g.slot || "—" },
            { mono: `${g.current_link_speed || "?"} x${g.current_link_width || "?"}` },
            { mono: `${g.max_link_speed || "?"} x${g.max_link_width || "?"}` },
            g.numa_node ?? "—",
            badge(g.degraded ? "Degraded" : "Optimal", g.degraded ? "warn" : "ok"),
          ])
        ),
      ])
    );
    frag.appendChild(
      el("div", { className: "section" }, [
        el("div", { className: "section-header" }, el("h2", { text: "NVMe Storage" })),
        dataTable(
          ["Device", "Model", "Firmware", "NUMA Node"],
          (t.nvme_devices || []).map((n) => [
            { mono: n.device || n.name || "—" },
            n.model || "—",
            { mono: n.firmware || "—" },
            n.numa_node ?? "—",
          ])
        ),
      ])
    );
    frag.appendChild(jsonDisclosure("Inspect raw Topology JSON", t));
    return frag;
  }

  function renderTuples() {
    const tuples = (state.tuples && state.tuples.tuples) || [];
    const frag = document.createDocumentFragment();
    frag.appendChild(pageHeader("Qualification Tuples & Gate", "Verify live host compliance against qualified hardware/runtime manifests", [], `${tuples.length} tuples`));
    frag.appendChild(
      dataTable(
        ["Tuple ID", "Tier", "Milestone", "Checked Date", "Actions"],
        tuples.map((t) => [
          { mono: t.tuple_id },
          badge(t.tier || "candidate", t.tier === "qualified" ? "ok" : "info"),
          t.milestone || "—",
          t.checked_date || "—",
          el("div", { className: "btn-row" }, [
            el("button", {
              type: "button",
              className: "btn sm",
              text: "Verify",
              onClick: async () => {
                try {
                  state.tupleResult = await apiGet(`/api/v1/tuples/${encodeURIComponent(t.tuple_id)}/verify`);
                  render();
                } catch (err) {
                  toast(`Verify failed: ${err.message}`, "danger");
                }
              },
            }),
            el("button", {
              type: "button",
              className: "btn sm primary",
              text: "Run Gate",
              onClick: async () => {
                try {
                  state.tupleResult = await apiGet(`/api/v1/tuples/${encodeURIComponent(t.tuple_id)}/gate`);
                  render();
                } catch (err) {
                  toast(`Gate failed: ${err.message}`, "danger");
                }
              },
            }),
          ]),
        ])
      )
    );
    if (state.tupleResult) {
      const tr = state.tupleResult;
      frag.appendChild(
        el("div", { className: "sg-panel" }, [
          el("h3", { text: `Result: ${tr.tuple_id} (${tr.passed ? "PASSED" : "FAILED"})` }),
          dataTable(
            ["Check", "Status", "Detail"],
            (tr.checks || []).map((c) => [
              { mono: c.name },
              badge(c.status.toUpperCase(), c.status === "pass" ? "ok" : c.status === "warn" ? "warn" : "danger"),
              c.detail || "",
            ])
          ),
        ])
      );
    }
    frag.appendChild(jsonDisclosure("Inspect raw Recommendation JSON", state.rec));
    return frag;
  }

  function renderProfiles() {
    const profs = (state.profs && state.profs.profiles) || [];
    const active = state.profs?.active_profile;
    const mut = Boolean(state.health?.mutations_enabled);
    const frag = document.createDocumentFragment();
    frag.appendChild(pageHeader("TuneD Profiles", `Active profile: ${active || "none"}`));
    frag.appendChild(
      dataTable(
        ["Profile", "Summary", "Status", "Action"],
        profs.map((p) => [
          { mono: p.name },
          p.summary || "—",
          p.name === active ? badge("Active", "ok") : badge("Available"),
          el("button", {
            type: "button",
            className: `btn sm ${p.name === active ? "" : "primary"}`,
            text: p.name === active ? "Selected" : "Activate",
            ...(mut && p.name !== active ? {} : { disabled: "" }),
            onClick: async () => {
              try {
                await apiRequest("/api/v1/profiles/select", "POST", { profile: p.name });
                toast(`Activated TuneD profile ${p.name}`, "ok");
                await loadAll();
              } catch (err) {
                toast(`Profile switch failed: ${err.message}`, "danger");
              }
            },
          }),
        ])
      )
    );
    frag.appendChild(jsonDisclosure("Inspect raw Profiles JSON", state.profs));
    return frag;
  }

  function renderRollback() {
    const rb = state.rb || {};
    const plan = state.rbPlan || {};
    const frag = document.createDocumentFragment();
    frag.appendChild(pageHeader("Rollback & Recovery", "Installed kernels, GRUB fallbacks, and last-known-good snapshot"));
    frag.appendChild(
      el("div", { className: "sg-panel" }, [
        el("h3", { text: "Rollback Readiness" }),
        kvList([
          ["Current Kernel", rb.current_kernel, true],
          ["Installed Kernels", (rb.installed_kernels || []).join(", ") || "—", true],
          ["GRUB Fallback Entries", String((rb.grub_entries || []).length)],
          ["Recovery Commands", String((plan.commands || []).length)],
        ]),
      ])
    );
    frag.appendChild(jsonDisclosure("Inspect raw Rollback & Plan JSON", { status: rb, plan }));
    return frag;
  }

  function renderBenchmarks() {
    const items = (state.benches && state.benches.benchmarks) || [];
    const frag = document.createDocumentFragment();
    frag.appendChild(pageHeader("Exported Benchmarks", "Reproducible benchmark manifests exported under /var/lib/smoothllm/benchmarks", [], `${items.length} files`));
    frag.appendChild(
      dataTable(
        ["File", "Timestamp (UTC)", "Kernel", "Results", "Action"],
        items.map((b) => [
          { mono: b.file },
          b.timestamp_utc || "—",
          { mono: b.kernel || "—" },
          b.result_count ?? 0,
          el("button", {
            type: "button",
            className: "btn sm",
            text: "Inspect",
            onClick: async () => {
              try {
                state.benchDetail = await apiGet(`/api/v1/benchmarks/${encodeURIComponent(b.file)}`);
                render();
              } catch (err) {
                toast(`Failed to load benchmark: ${err.message}`, "danger");
              }
            },
          }),
        ])
      )
    );
    if (state.benchDetail) {
      frag.appendChild(el("pre", { className: "code-block", text: JSON.stringify(state.benchDetail, null, 2) }));
    }
    return frag;
  }

  function render() {
    if (!state.health) return;
    pageRoot.innerHTML = "";
    const renderers = {
      dashboard: renderDashboard,
      radiance: renderRadiance,
      network: renderNetwork,
      power: renderPower,
      hardware: renderHardware,
      topology: renderTopology,
      tuples: renderTuples,
      profiles: renderProfiles,
      rollback: renderRollback,
      benchmarks: renderBenchmarks,
    };
    const fn = renderers[state.route] || renderDashboard;
    pageRoot.appendChild(fn());
  }

  async function loadAll() {
    try {
      const [health, diag, topo, network, smoothinfer, radiance, power, tuples, rec, rb, rbPlan, profs, benches] = await Promise.all([
        apiGet("/api/v1/health"),
        apiGet("/api/v1/diagnostics"),
        apiGet("/api/v1/topology"),
        apiGet("/api/v1/network"),
        apiGet("/api/v1/smoothinfer?probe_live=0"),
        apiGet("/api/v1/radiance"),
        apiGet("/api/v1/power"),
        apiGet("/api/v1/tuples"),
        apiGet("/api/v1/tuples/recommend"),
        apiGet("/api/v1/rollback"),
        apiGet("/api/v1/rollback/plan"),
        apiGet("/api/v1/profiles"),
        apiGet("/api/v1/benchmarks"),
      ]);
      Object.assign(state, { health, diag, topo, network, smoothinfer, radiance, power, tuples, rec, rb, rbPlan, profs, benches });

      topbarHost.innerHTML = `<span class="status-dot ok"></span><strong>${esc(diag.os?.pretty_name || "SmoothLLM")}</strong><span>· ${esc(diag.kernel?.release || "")}</span>`;
      sidebarFooter.textContent = `v${health.version} · ${health.mutations_enabled ? "writable" : "read-only"}`;
      mutationBadge.textContent = health.mutations_enabled ? "mutations: enabled" : "read-only";
      mutationBadge.className = `badge ${health.mutations_enabled ? "ok" : "warn"}`;

      navButtons.forEach((btn) => btn.classList.toggle("active", btn.dataset.route === state.route));
      render();
    } catch (err) {
      topbarHost.innerHTML = `<span class="status-dot danger"></span><span>Error: ${esc(err.message)}</span>`;
      pageRoot.innerHTML = `<div class="sg-notice danger">Failed to load API: ${esc(err.message)}</div>`;
    }
  }

  refreshBtn.addEventListener("click", () => void loadAll());
  loadAll();
})();
