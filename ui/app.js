(() => {
  const tokenInput = document.getElementById("token-input");
  const refreshBtn = document.getElementById("refresh-btn");
  const modelSearch = document.getElementById("model-search");
  const modelSourceFilter = document.getElementById("model-source-filter");
  const extraDirInput = document.getElementById("extra-dir-input");
  const addDirBtn = document.getElementById("add-dir-btn");
  const extraDirsChips = document.getElementById("extra-dirs-chips");
  const tabModels = document.getElementById("tab-models");
  const tabEngines = document.getElementById("tab-engines");
  const panelModels = document.getElementById("panel-models");
  const panelEngines = document.getElementById("panel-engines");
  const modal = document.getElementById("cleanup-modal");
  const modalTitle = document.getElementById("modal-title");
  const modalSummary = document.getElementById("modal-summary");
  const modalNotes = document.getElementById("modal-notes");
  const modalPaths = document.getElementById("modal-paths");
  const modalCancel = document.getElementById("modal-cancel");
  const modalConfirm = document.getElementById("modal-confirm");

  const savedToken = sessionStorage.getItem("smoothllm_admin_token") || "";
  tokenInput.value = savedToken;

  let extraDirs = [];
  try {
    extraDirs = JSON.parse(localStorage.getItem("smoothllm_extra_model_dirs") || "[]");
    if (!Array.isArray(extraDirs)) extraDirs = [];
  } catch {
    extraDirs = [];
  }

  let latestStorage = null;
  let mutationsEnabled = false;
  let pendingConfirmAction = null;

  function saveExtraDirs() {
    localStorage.setItem("smoothllm_extra_model_dirs", JSON.stringify(extraDirs));
  }

  function showFeedback(message, isError = false) {
    const el = document.getElementById("storage-feedback");
    el.hidden = false;
    el.className = isError ? "banner banner-warn" : "banner banner-ok";
    el.textContent = message;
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

  const apiGet = (path) => apiRequest(path, "GET");

  function storageQueryUrl() {
    if (!extraDirs.length) return "/api/v1/storage";
    const qs = extraDirs.map((d) => `dir=${encodeURIComponent(d)}`).join("&");
    return `/api/v1/storage?${qs}`;
  }

  function renderExtraDirChips() {
    extraDirsChips.innerHTML = "";
    extraDirs.forEach((dirPath) => {
      const chip = document.createElement("span");
      chip.className = "chip";
      const label = document.createElement("span");
      label.textContent = dirPath;
      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.textContent = "×";
      rmBtn.title = `Remove ${dirPath}`;
      rmBtn.addEventListener("click", () => {
        extraDirs = extraDirs.filter((d) => d !== dirPath);
        saveExtraDirs();
        renderExtraDirChips();
        void refreshStorageOnly();
      });
      chip.append(label, rmBtn);
      extraDirsChips.appendChild(chip);
    });
  }

  async function openCleanupModal(title, payload) {
    try {
      const preview = await apiRequest("/api/v1/storage/clean", "POST", {
        ...payload,
        extra_dirs: extraDirs,
        dry_run: true,
      });

      modalTitle.textContent = title;
      modalSummary.textContent = `Dry-run preview: this will reclaim ${preview.freed_human || "0 B"}.`;

      const notes = [];
      const paths = [];
      if (preview.removed) {
        preview.removed.forEach((item) => {
          (item.paths || []).forEach((p) => paths.push(p));
          if (item.shared_blobs_preserved && item.shared_blobs_preserved.length) {
            notes.push(`Preserving ${item.shared_blobs_preserved.length} shared Ollama blob(s) still used by other models.`);
          }
        });
      }
      if (preview.items) {
        preview.items.forEach((item) => paths.push(`${item.path} (${item.human})`));
      }
      if (preview.cleaned) {
        preview.cleaned.forEach((item) => paths.push(`${item.path} (${item.human})`));
      }
      if (preview.skipped_running_count) {
        notes.push(`Skipping ${preview.skipped_running_count} artifact(s) belonging to currently running inference engine(s).`);
      }

      if (notes.length) {
        modalNotes.hidden = false;
        modalNotes.textContent = notes.join(" ");
      } else {
        modalNotes.hidden = true;
      }

      modalPaths.textContent = paths.length ? paths.join("\n") : "(No files will be deleted.)";
      modalConfirm.disabled = paths.length === 0;

      pendingConfirmAction = async () => {
        const res = await apiRequest("/api/v1/storage/clean", "POST", {
          ...payload,
          extra_dirs: extraDirs,
          dry_run: false,
        });
        showFeedback(`${title} complete — freed ${res.freed_human || "0 B"}.`);
        await refreshStorageOnly();
      };

      modal.showModal();
    } catch (err) {
      showFeedback(`Cleanup preview failed: ${err.message}`, true);
    }
  }

  function renderStorage(storage) {
    latestStorage = storage;
    const s = storage.summary;
    const readonlyBanner = document.getElementById("storage-readonly-banner");
    readonlyBanner.hidden = mutationsEnabled;

    // KPI tiles
    const kpis = document.getElementById("storage-kpis");
    kpis.innerHTML = "";
    const tiles = [
      { label: "Models", value: s.models_human, sub: `${s.model_count} model(s)` },
      { label: "Incomplete / Orphan Junk", value: s.prunable_model_junk_human, sub: `${storage.models.prunable_count} item(s)` },
      { label: "Engine Caches & Leftovers", value: s.engine_artifacts_human, sub: `${s.engine_artifact_count} location(s)` },
      { label: "Quick-Reclaimable", value: s.quick_reclaimable_human, sub: "Caches + incomplete + orphans" },
    ];
    tiles.forEach((t) => {
      const box = document.createElement("div");
      box.className = "kpi";
      box.innerHTML = `<div class="kpi-label"></div><div class="kpi-value"></div><div class="kpi-sub"></div>`;
      box.querySelector(".kpi-label").textContent = t.label;
      box.querySelector(".kpi-value").textContent = t.value;
      box.querySelector(".kpi-sub").textContent = t.sub;
      kpis.appendChild(box);
    });

    // Quick-action buttons
    const quick = document.getElementById("storage-quick-actions");
    quick.innerHTML = "";

    const pruneBtn = document.createElement("button");
    pruneBtn.type = "button";
    pruneBtn.textContent = `Prune Junk (${s.prunable_model_junk_human})`;
    pruneBtn.disabled = !mutationsEnabled || storage.models.prunable_count === 0;
    pruneBtn.addEventListener("click", () => {
      void openCleanupModal("Prune Incomplete Downloads & Orphaned Blobs", { action: "prune" });
    });
    quick.appendChild(pruneBtn);

    const cleanAllBtn = document.createElement("button");
    cleanAllBtn.type = "button";
    cleanAllBtn.className = "btn-danger";
    cleanAllBtn.textContent = `Clean Idle Engine Caches (${s.engine_artifacts_human})`;
    cleanAllBtn.disabled = !mutationsEnabled || s.engine_artifact_count === 0;
    cleanAllBtn.addEventListener("click", () => {
      void openCleanupModal("Clean All Idle Inference Engine Caches", { action: "clean_engines", engines: ["all"] });
    });
    quick.appendChild(cleanAllBtn);

    renderModelsTable();
    renderEnginesTable();
  }

  function renderModelsTable() {
    if (!latestStorage) return;
    const query = (modelSearch.value || "").trim().toLowerCase();
    const src = modelSourceFilter.value;
    const models = (latestStorage.models.models || []).filter((m) => {
      if (src && m.source !== src) return false;
      if (query && !m.name.toLowerCase().includes(query) && !m.path.toLowerCase().includes(query)) return false;
      return true;
    });

    document.getElementById("tab-models-count").textContent = String(models.length);
    const tbody = document.getElementById("models-tbody");
    tbody.innerHTML = "";

    if (!models.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6;
      td.className = "muted";
      td.textContent = "No models matched. Add a custom folder above if your models live in a non-default path.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    models.forEach((m) => {
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      tdName.textContent = m.name;
      if (m.incomplete) {
        const badge = document.createElement("span");
        badge.className = "pill pill-warn";
        badge.style.marginLeft = "0.4rem";
        badge.textContent = "incomplete";
        tdName.appendChild(badge);
      }

      const tdSrc = document.createElement("td");
      const srcPill = document.createElement("span");
      srcPill.className = "pill pill-accent";
      srcPill.textContent = m.source;
      tdSrc.appendChild(srcPill);

      const tdFmt = document.createElement("td");
      tdFmt.textContent = m.format;

      const tdSize = document.createElement("td");
      tdSize.className = "num";
      tdSize.textContent = m.size_human;

      const tdPath = document.createElement("td");
      tdPath.className = "path-cell";
      tdPath.textContent = m.path;
      tdPath.title = m.path;

      const tdAct = document.createElement("td");
      tdAct.className = "actions-col";
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn-danger btn-sm";
      delBtn.textContent = "Delete";
      delBtn.disabled = !mutationsEnabled;
      delBtn.addEventListener("click", () => {
        void openCleanupModal(`Delete Model: ${m.name}`, { action: "remove_model", query: m.id });
      });
      tdAct.appendChild(delBtn);

      tr.append(tdName, tdSrc, tdFmt, tdSize, tdPath, tdAct);
      tbody.appendChild(tr);
    });
  }

  function renderEnginesTable() {
    if (!latestStorage) return;
    const artifacts = latestStorage.engines.artifacts || [];
    document.getElementById("tab-engines-count").textContent = String(artifacts.length);
    const tbody = document.getElementById("engines-tbody");
    tbody.innerHTML = "";

    if (!artifacts.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 7;
      td.className = "muted";
      td.textContent = "No inference engine caches or leftovers detected.";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    artifacts.forEach((a) => {
      const tr = document.createElement("tr");

      const tdEng = document.createElement("td");
      const engPill = document.createElement("span");
      engPill.className = "pill pill-accent";
      engPill.textContent = a.engine;
      tdEng.appendChild(engPill);

      const tdCat = document.createElement("td");
      tdCat.textContent = a.category;

      const tdDesc = document.createElement("td");
      tdDesc.textContent = a.description;

      const tdSize = document.createElement("td");
      tdSize.className = "num";
      tdSize.textContent = a.size_human;

      const tdStatus = document.createElement("td");
      const stPill = document.createElement("span");
      stPill.className = a.safe_to_clean ? "pill pill-ok" : "pill pill-warn";
      stPill.textContent = a.safe_to_clean ? "idle" : "running";
      tdStatus.appendChild(stPill);

      const tdPath = document.createElement("td");
      tdPath.className = "path-cell";
      tdPath.textContent = a.path;
      tdPath.title = a.path;

      const tdAct = document.createElement("td");
      tdAct.className = "actions-col";
      const cleanBtn = document.createElement("button");
      cleanBtn.type = "button";
      cleanBtn.className = "btn-danger btn-sm";
      cleanBtn.textContent = a.safe_to_clean ? "Clean" : "Stop Engine First";
      cleanBtn.disabled = !mutationsEnabled || !a.safe_to_clean;
      cleanBtn.addEventListener("click", () => {
        void openCleanupModal(`Clean ${a.engine} (${a.category})`, {
          action: "clean_engines",
          engines: [a.engine],
          categories: [a.category],
        });
      });
      tdAct.appendChild(cleanBtn);

      tr.append(tdEng, tdCat, tdDesc, tdSize, tdStatus, tdPath, tdAct);
      tbody.appendChild(tr);
    });
  }

  async function refreshStorageOnly() {
    try {
      const storage = await apiGet(storageQueryUrl());
      renderStorage(storage);
    } catch (err) {
      showFeedback(`Failed to refresh storage: ${err.message}`, true);
    }
  }

  async function loadAll() {
    const diagStatus = document.getElementById("diag-status");
    const diagOut = document.getElementById("diag-output");
    const topoOut = document.getElementById("topology-output");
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
      const [health, diag, topo, power, storage, tuples, rec, rb, rbPlan, profs, benches] = await Promise.all([
        apiGet("/api/v1/health"),
        apiGet("/api/v1/diagnostics"),
        apiGet("/api/v1/topology"),
        apiGet("/api/v1/power"),
        apiGet(storageQueryUrl()),
        apiGet("/api/v1/tuples"),
        apiGet("/api/v1/tuples/recommend"),
        apiGet("/api/v1/rollback"),
        apiGet("/api/v1/rollback/plan"),
        apiGet("/api/v1/profiles"),
        apiGet("/api/v1/benchmarks"),
      ]);

      mutationsEnabled = Boolean(health.mutations_enabled);
      renderExtraDirChips();
      renderStorage(storage);

      diagStatus.textContent = `${diag.os.pretty_name} | Kernel ${diag.kernel.release} | ${diag.cpu.model_name}`;
      diagOut.textContent = JSON.stringify(diag, null, 2);
      topoOut.textContent = JSON.stringify(topo, null, 2);
      powerCtrls.innerHTML = "";
      if (mutationsEnabled) {
        const wolBtn = document.createElement("button");
        wolBtn.type = "button";
        wolBtn.textContent = "Arm Wake-on-LAN";
        wolBtn.addEventListener("click", async () => {
          try {
            const res = await apiRequest("/api/v1/power/enable-wol", "POST", {});
            powerOut.textContent = JSON.stringify(res, null, 2);
          } catch (err) {
            powerOut.textContent = `Error: ${err.message}`;
          }
        });
        powerCtrls.appendChild(wolBtn);
      }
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
      if (mutationsEnabled) {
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

  modelSearch.addEventListener("input", renderModelsTable);
  modelSourceFilter.addEventListener("change", renderModelsTable);
  addDirBtn.addEventListener("click", () => {
    const val = extraDirInput.value.trim();
    if (!val) return;
    if (!extraDirs.includes(val)) {
      extraDirs.push(val);
      saveExtraDirs();
      renderExtraDirChips();
    }
    extraDirInput.value = "";
    void refreshStorageOnly();
  });

  tabModels.addEventListener("click", () => {
    tabModels.classList.add("active");
    tabModels.setAttribute("aria-selected", "true");
    tabEngines.classList.remove("active");
    tabEngines.setAttribute("aria-selected", "false");
    panelModels.hidden = false;
    panelEngines.hidden = true;
  });

  tabEngines.addEventListener("click", () => {
    tabEngines.classList.add("active");
    tabEngines.setAttribute("aria-selected", "true");
    tabModels.classList.remove("active");
    tabModels.setAttribute("aria-selected", "false");
    panelEngines.hidden = false;
    panelModels.hidden = true;
  });

  modalCancel.addEventListener("click", () => {
    pendingConfirmAction = null;
    modal.close();
  });

  modalConfirm.addEventListener("click", async () => {
    if (!pendingConfirmAction) return;
    const fn = pendingConfirmAction;
    pendingConfirmAction = null;
    modal.close();
    try {
      await fn();
    } catch (err) {
      showFeedback(`Cleanup failed: ${err.message}`, true);
    }
  });

  refreshBtn.addEventListener("click", loadAll);
  loadAll();
})();
