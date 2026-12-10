(() => {
  const tokenInput = document.getElementById("token-input");
  const refreshBtn = document.getElementById("refresh-btn");

  const savedToken = sessionStorage.getItem("smoothllm_admin_token") || "";
  tokenInput.value = savedToken;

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

  const apiGet = (path) => apiRequest(path, "GET");

  function makeField(labelText, inputEl) {
    const wrap = document.createElement("label");
    wrap.className = "form-field";
    const span = document.createElement("span");
    span.textContent = labelText;
    wrap.appendChild(span);
    wrap.appendChild(inputEl);
    return wrap;
  }

  function renderNetworkCard(container, output, network, mutationsEnabled, onDone) {
    container.innerHTML = "";
    const ifaces = network.interfaces || [];
    const summary = document.createElement("div");
    summary.className = "btn-row";
    ifaces.forEach((nic) => {
      const badge = document.createElement("span");
      badge.className = `badge ${nic.operstate === "up" ? "badge-ok" : "badge-warn"}`;
      const ipList = (nic.addresses || []).filter((a) => a.family === "inet").map((a) => a.address).join(", ");
      badge.textContent = `${nic.interface} (${nic.mode}${ipList ? `: ${ipList}` : ""})`;
      summary.appendChild(badge);
    });
    container.appendChild(summary);

    if (!mutationsEnabled) {
      const note = document.createElement("div");
      note.className = "muted";
      note.textContent = "Read-only mode (enable --allow-mutations to edit network configuration).";
      container.appendChild(note);
      return;
    }

    const form = document.createElement("form");
    const grid = document.createElement("div");
    grid.className = "form-grid";

    const ifaceSel = document.createElement("select");
    ifaces.forEach((nic) => {
      const opt = document.createElement("option");
      opt.value = nic.interface;
      opt.textContent = `${nic.interface} (${nic.mac})`;
      ifaceSel.appendChild(opt);
    });

    const modeSel = document.createElement("select");
    ["static", "dhcp"].forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m;
      opt.textContent = m.toUpperCase();
      modeSel.appendChild(opt);
    });

    const addrIn = document.createElement("input");
    addrIn.placeholder = "192.168.1.252/23";
    const gwIn = document.createElement("input");
    gwIn.placeholder = "192.168.1.1";
    const dnsIn = document.createElement("input");
    dnsIn.placeholder = "192.168.1.1, 1.1.1.1";
    const metricIn = document.createElement("input");
    metricIn.type = "number";
    metricIn.min = "0";
    metricIn.placeholder = "100";

    function syncSelectedIface() {
      const nic = ifaces.find((n) => n.interface === ifaceSel.value);
      if (!nic) return;
      modeSel.value = nic.mode || "dhcp";
      const sc = nic.static_config || {};
      addrIn.value = sc.address || ((nic.addresses || []).find((a) => a.family === "inet")?.address || "");
      gwIn.value = sc.gateway || nic.gateway || "";
      dnsIn.value = (sc.dns || []).join(", ");
      metricIn.value = sc.metric != null ? String(sc.metric) : (nic.metric != null ? String(nic.metric) : "");
    }
    ifaceSel.addEventListener("change", syncSelectedIface);
    syncSelectedIface();

    grid.appendChild(makeField("Interface", ifaceSel));
    grid.appendChild(makeField("Mode", modeSel));
    grid.appendChild(makeField("Address (CIDR)", addrIn));
    grid.appendChild(makeField("Gateway", gwIn));
    grid.appendChild(makeField("DNS", dnsIn));
    grid.appendChild(makeField("Metric", metricIn));
    form.appendChild(grid);

    const btnRow = document.createElement("div");
    btnRow.className = "btn-row";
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

    const dryBtn = document.createElement("button");
    dryBtn.type = "button";
    dryBtn.textContent = "Dry-Run Network";
    dryBtn.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/v1/network/configure", "POST", buildPayload(true));
        output.textContent = JSON.stringify(res, null, 2);
      } catch (err) {
        output.textContent = `Error: ${err.message}`;
      }
    });

    const applyBtn = document.createElement("button");
    applyBtn.type = "submit";
    applyBtn.textContent = "Apply Network";

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await apiRequest("/api/v1/network/configure", "POST", buildPayload(false));
        output.textContent = JSON.stringify(res, null, 2);
        onDone();
      } catch (err) {
        output.textContent = `Error: ${err.message}`;
      }
    });

    btnRow.appendChild(applyBtn);
    btnRow.appendChild(dryBtn);
    form.appendChild(btnRow);
    container.appendChild(form);
  }

  function renderRadianceCard(container, output, radiance, mutationsEnabled, onDone) {
    container.innerHTML = "";
    const svc = radiance.service || {};
    const statusRow = document.createElement("div");
    statusRow.className = "btn-row";
    const svcBadge = document.createElement("span");
    svcBadge.className = `badge ${svc.active ? "badge-ok" : "badge-warn"}`;
    svcBadge.textContent = `${svc.unit || "radiance.service"}: ${svc.active_state || "unknown"} (${svc.enabled_state || "unknown"})`;
    statusRow.appendChild(svcBadge);
    container.appendChild(statusRow);

    if (!mutationsEnabled) {
      const note = document.createElement("div");
      note.className = "muted";
      note.textContent = "Read-only mode (enable --allow-mutations to configure or control Radiance).";
      container.appendChild(note);
      return;
    }

    const svcBtns = document.createElement("div");
    svcBtns.className = "btn-row";
    ["start", "restart", "stop"].forEach((action) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = `${action[0].toUpperCase()}${action.slice(1)} Radiance`;
      if (action === "stop") btn.className = "danger";
      btn.addEventListener("click", async () => {
        try {
          const res = await apiRequest("/api/v1/radiance/service", "POST", { action });
          output.textContent = JSON.stringify(res, null, 2);
          onDone();
        } catch (err) {
          output.textContent = `Error: ${err.message}`;
        }
      });
      svcBtns.appendChild(btn);
    });
    container.appendChild(svcBtns);

    const cfg = radiance.config || {};
    const form = document.createElement("form");
    const grid = document.createElement("div");
    grid.className = "form-grid";

    const kvSel = document.createElement("select");
    ["i8", "bf16", "f16", "fp8", "q8_0", "f32"].forEach((dt) => {
      const opt = document.createElement("option");
      opt.value = dt;
      opt.textContent = dt;
      kvSel.appendChild(opt);
    });
    if (cfg["kv-cache-dtype"]) kvSel.value = String(cfg["kv-cache-dtype"]);

    const slotsIn = document.createElement("input");
    slotsIn.type = "number";
    slotsIn.min = "1";
    slotsIn.value = cfg["max-num-seqs"] != null ? String(cfg["max-num-seqs"]) : "8";

    const lenIn = document.createElement("input");
    lenIn.type = "number";
    lenIn.min = "1";
    lenIn.value = cfg["max-model-len"] != null ? String(cfg["max-model-len"]) : "131072";

    const tpIn = document.createElement("input");
    tpIn.type = "number";
    tpIn.min = "1";
    tpIn.value = cfg.tp != null ? String(cfg.tp) : "2";

    const restartChk = document.createElement("input");
    restartChk.type = "checkbox";
    restartChk.checked = true;

    grid.appendChild(makeField("KV Cache Dtype", kvSel));
    grid.appendChild(makeField("Slots (max-num-seqs)", slotsIn));
    grid.appendChild(makeField("Max Model Len", lenIn));
    grid.appendChild(makeField("Tensor Parallel (tp)", tpIn));
    grid.appendChild(makeField("Restart after save", restartChk));
    form.appendChild(grid);

    const yamlArea = document.createElement("textarea");
    yamlArea.value = radiance.raw_yaml || "";
    yamlArea.placeholder = "Optional raw YAML override...";
    form.appendChild(makeField("Raw radiance.yaml (use Save Raw YAML to apply directly)", yamlArea));

    const btnRow = document.createElement("div");
    btnRow.className = "btn-row";
    const saveFieldsBtn = document.createElement("button");
    saveFieldsBtn.type = "submit";
    saveFieldsBtn.textContent = "Save Radiance Config";

    const dryBtn = document.createElement("button");
    dryBtn.type = "button";
    dryBtn.textContent = "Validate / Dry-Run";
    dryBtn.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/v1/radiance/configure", "POST", {
          kv_cache_dtype: kvSel.value,
          max_num_seqs: Number(slotsIn.value),
          max_model_len: Number(lenIn.value),
          tp: Number(tpIn.value),
          restart: restartChk.checked,
          dry_run: true,
        });
        output.textContent = JSON.stringify(res, null, 2);
      } catch (err) {
        output.textContent = `Error: ${err.message}`;
      }
    });

    const saveRawBtn = document.createElement("button");
    saveRawBtn.type = "button";
    saveRawBtn.textContent = "Save Raw YAML";
    saveRawBtn.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/v1/radiance/configure", "POST", {
          raw_yaml: yamlArea.value,
          restart: restartChk.checked,
        });
        output.textContent = JSON.stringify(res, null, 2);
        onDone();
      } catch (err) {
        output.textContent = `Error: ${err.message}`;
      }
    });

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await apiRequest("/api/v1/radiance/configure", "POST", {
          kv_cache_dtype: kvSel.value,
          max_num_seqs: Number(slotsIn.value),
          max_model_len: Number(lenIn.value),
          tp: Number(tpIn.value),
          restart: restartChk.checked,
        });
        output.textContent = JSON.stringify(res, null, 2);
        onDone();
      } catch (err) {
        output.textContent = `Error: ${err.message}`;
      }
    });

    btnRow.appendChild(saveFieldsBtn);
    btnRow.appendChild(dryBtn);
    btnRow.appendChild(saveRawBtn);
    form.appendChild(btnRow);
    container.appendChild(form);
  }

  function renderPowerCard(container, output, power, mutationsEnabled, onDone) {
    container.innerHTML = "";
    const daemon = power.sleep_daemon || {};
    const statusRow = document.createElement("div");
    statusRow.className = "btn-row";
    const wolBadge = document.createElement("span");
    wolBadge.className = `badge ${power.wol_ready ? "badge-ok" : "badge-warn"}`;
    wolBadge.textContent = `WoL: ${power.wol_ready ? "armed" : "not armed"}`;
    const daemonBadge = document.createElement("span");
    daemonBadge.className = `badge ${daemon.active ? "badge-ok" : "badge-warn"}`;
    daemonBadge.textContent = `Sleep daemon: ${daemon.active_state || "unknown"} (${daemon.enabled_state || "unknown"})`;
    statusRow.appendChild(wolBadge);
    statusRow.appendChild(daemonBadge);
    container.appendChild(statusRow);

    if (!mutationsEnabled) {
      return;
    }

    const actionRow = document.createElement("div");
    actionRow.className = "btn-row";
    const wolBtn = document.createElement("button");
    wolBtn.type = "button";
    wolBtn.textContent = "Arm Wake-on-LAN";
    wolBtn.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/v1/power/enable-wol", "POST", {});
        output.textContent = JSON.stringify(res, null, 2);
        onDone();
      } catch (err) {
        output.textContent = `Error: ${err.message}`;
      }
    });

    const daemonBtn = document.createElement("button");
    daemonBtn.type = "button";
    daemonBtn.textContent = daemon.enabled ? "Disable Idle Auto-Sleep" : "Enable Idle Auto-Sleep";
    daemonBtn.addEventListener("click", async () => {
      try {
        const res = await apiRequest("/api/v1/power/sleep-daemon", "POST", {
          enabled: !daemon.enabled,
        });
        output.textContent = JSON.stringify(res, null, 2);
        onDone();
      } catch (err) {
        output.textContent = `Error: ${err.message}`;
      }
    });
    actionRow.appendChild(wolBtn);
    actionRow.appendChild(daemonBtn);
    container.appendChild(actionRow);

    const cfg = power.config || {};
    const form = document.createElement("form");
    const grid = document.createElement("div");
    grid.className = "form-grid";

    const timeoutMinIn = document.createElement("input");
    timeoutMinIn.type = "number";
    timeoutMinIn.min = "1";
    timeoutMinIn.step = "1";
    timeoutMinIn.value = String(Math.max(1, Math.round((cfg.idle_timeout_s ?? 900) / 60)));

    const pollIn = document.createElement("input");
    pollIn.type = "number";
    pollIn.min = "1";
    pollIn.value = String(cfg.poll_interval_s ?? 30);

    const loadIn = document.createElement("input");
    loadIn.type = "number";
    loadIn.step = "0.05";
    loadIn.min = "0";
    loadIn.value = String(cfg.max_load_per_core ?? 0.2);

    const gpuBusyIn = document.createElement("input");
    gpuBusyIn.type = "number";
    gpuBusyIn.min = "0";
    gpuBusyIn.max = "100";
    gpuBusyIn.value = String(cfg.max_gpu_busy_percent ?? 5);

    const portsIn = document.createElement("input");
    portsIn.value = (cfg.watched_tcp_ports || [22, 8000, 8080, 11434]).join(", ");

    const stopSvcsIn = document.createElement("input");
    stopSvcsIn.value = (cfg.stop_services_before_sleep || ["radiance.service"]).join(", ");

    const ignoreVramChk = document.createElement("input");
    ignoreVramChk.type = "checkbox";
    ignoreVramChk.checked = Boolean(cfg.ignore_vram_residency ?? true);

    const reqWolChk = document.createElement("input");
    reqWolChk.type = "checkbox";
    reqWolChk.checked = Boolean(cfg.require_wol_armed ?? true);

    grid.appendChild(makeField("Idle Timeout (min)", timeoutMinIn));
    grid.appendChild(makeField("Poll Interval (s)", pollIn));
    grid.appendChild(makeField("Max Load / Core", loadIn));
    grid.appendChild(makeField("Max GPU Busy (%)", gpuBusyIn));
    grid.appendChild(makeField("Watched TCP Ports", portsIn));
    grid.appendChild(makeField("Stop Services Before Sleep", stopSvcsIn));
    grid.appendChild(makeField("Ignore VRAM Residency", ignoreVramChk));
    grid.appendChild(makeField("Require WoL Armed", reqWolChk));
    form.appendChild(grid);

    const btnRow = document.createElement("div");
    btnRow.className = "btn-row";
    const saveBtn = document.createElement("button");
    saveBtn.type = "submit";
    saveBtn.textContent = "Save Power Policy";
    btnRow.appendChild(saveBtn);
    form.appendChild(btnRow);

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const ports = portsIn.value.split(",").map((s) => Number(s.trim())).filter((n) => !Number.isNaN(n) && n > 0);
        const stopServices = stopSvcsIn.value.split(",").map((s) => s.trim()).filter(Boolean);
        const res = await apiRequest("/api/v1/power/config", "POST", {
          idle_timeout_s: Math.max(60, Math.round(Number(timeoutMinIn.value) * 60)),
          poll_interval_s: Number(pollIn.value),
          max_load_per_core: Number(loadIn.value),
          max_gpu_busy_percent: Number(gpuBusyIn.value),
          watched_tcp_ports: ports,
          stop_services_before_sleep: stopServices,
          ignore_vram_residency: ignoreVramChk.checked,
          require_wol_armed: reqWolChk.checked,
        });
        output.textContent = JSON.stringify(res, null, 2);
        onDone();
      } catch (err) {
        output.textContent = `Error: ${err.message}`;
      }
    });

    container.appendChild(form);
  }

  async function loadAll() {
    const diagStatus = document.getElementById("diag-status");
    const diagOut = document.getElementById("diag-output");
    const topoOut = document.getElementById("topology-output");
    const netCtrls = document.getElementById("network-controls");
    const netOut = document.getElementById("network-output");
    const radCtrls = document.getElementById("radiance-controls");
    const radOut = document.getElementById("radiance-output");
    const powerCtrls = document.getElementById("power-controls");
    const powerOut = document.getElementById("power-output");
    const tupleCtrls = document.getElementById("tuple-controls");
    const tupleOut = document.getElementById("tuple-output");
    const rollbackOut = document.getElementById("rollback-output");
    const profileCtrls = document.getElementById("profile-controls");
    const profilesOut = document.getElementById("profiles-output");
    const benchList = document.getElementById("bench-list");
    const benchOut = document.getElementById("bench-output");

    try {
      const [health, diag, topo, network, radiance, power, tuples, rec, rb, rbPlan, profs, benches] = await Promise.all([
        apiGet("/api/v1/health"),
        apiGet("/api/v1/diagnostics"),
        apiGet("/api/v1/topology"),
        apiGet("/api/v1/network"),
        apiGet("/api/v1/radiance"),
        apiGet("/api/v1/power"),
        apiGet("/api/v1/tuples"),
        apiGet("/api/v1/tuples/recommend"),
        apiGet("/api/v1/rollback"),
        apiGet("/api/v1/rollback/plan"),
        apiGet("/api/v1/profiles"),
        apiGet("/api/v1/benchmarks"),
      ]);

      diagStatus.textContent = `${diag.os.pretty_name} | Kernel ${diag.kernel.release} | ${diag.cpu.model_name}`;
      diagOut.textContent = JSON.stringify(diag, null, 2);
      topoOut.textContent = JSON.stringify(topo, null, 2);

      renderNetworkCard(netCtrls, netOut, network, health.mutations_enabled, loadAll);
      netOut.textContent = JSON.stringify(network, null, 2);

      renderRadianceCard(radCtrls, radOut, radiance, health.mutations_enabled, loadAll);
      radOut.textContent = JSON.stringify(radiance, null, 2);

      renderPowerCard(powerCtrls, powerOut, power, health.mutations_enabled, loadAll);
      powerOut.textContent = JSON.stringify(power, null, 2);

      tupleCtrls.innerHTML = "";
      (tuples.tuples || []).forEach((t) => {
        const verifyBtn = document.createElement("button");
        verifyBtn.type = "button";
        verifyBtn.textContent = `Verify ${t.tuple_id}`;
        verifyBtn.addEventListener("click", async () => {
          try {
            const res = await apiGet(`/api/v1/tuples/${encodeURIComponent(t.tuple_id)}/verify`);
            tupleOut.textContent = JSON.stringify(res, null, 2);
          } catch (err) {
            tupleOut.textContent = `Error: ${err.message}`;
          }
        });
        tupleCtrls.appendChild(verifyBtn);

        const gateBtn = document.createElement("button");
        gateBtn.type = "button";
        gateBtn.textContent = `Gate ${t.tuple_id}`;
        gateBtn.addEventListener("click", async () => {
          try {
            const res = await apiGet(`/api/v1/tuples/${encodeURIComponent(t.tuple_id)}/gate`);
            tupleOut.textContent = JSON.stringify(res, null, 2);
          } catch (err) {
            tupleOut.textContent = `Error: ${err.message}`;
          }
        });
        tupleCtrls.appendChild(gateBtn);
      });
      tupleOut.textContent = JSON.stringify({ recommendation: rec, tuples: tuples.tuples }, null, 2);

      rollbackOut.textContent = JSON.stringify({ status: rb, plan: rbPlan }, null, 2);

      profileCtrls.innerHTML = "";
      if (health.mutations_enabled) {
        (profs.profiles || []).forEach((p) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.textContent = `Select ${p.name}`;
          btn.addEventListener("click", async () => {
            try {
              const res = await apiRequest("/api/v1/profiles/select", "POST", { profile: p.name });
              profilesOut.textContent = JSON.stringify(res, null, 2);
            } catch (err) {
              profilesOut.textContent = `Error: ${err.message}`;
            }
          });
          profileCtrls.appendChild(btn);
        });
      }
      profilesOut.textContent = JSON.stringify(profs, null, 2);

      const items = benches.benchmarks || [];
      benchList.innerHTML = "";
      if (items.length === 0) {
        benchList.textContent = "No exported benchmark JSON files found.";
        benchOut.textContent = "";
      } else {
        items.forEach((b) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.textContent = b.file;
          btn.addEventListener("click", async () => {
            try {
              const detail = await apiGet(`/api/v1/benchmarks/${encodeURIComponent(b.file)}`);
              benchOut.textContent = JSON.stringify(detail, null, 2);
            } catch (err) {
              benchOut.textContent = `Error: ${err.message}`;
            }
          });
          benchList.appendChild(btn);
        });
        benchOut.textContent = JSON.stringify(items, null, 2);
      }
    } catch (err) {
      diagStatus.textContent = `Error: ${err.message}`;
    }
  }

  refreshBtn.addEventListener("click", loadAll);
  loadAll();
})();
