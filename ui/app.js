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

  async function loadAll() {
    const diagStatus = document.getElementById("diag-status");
    const diagOut = document.getElementById("diag-output");
    const topoOut = document.getElementById("topology-output");
    const powerCtrls = document.getElementById("power-controls");
    const powerOut = document.getElementById("power-output");
    const storageCtrls = document.getElementById("storage-controls");
    const storageOut = document.getElementById("storage-output");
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
        apiGet("/api/v1/storage"),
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
      powerCtrls.innerHTML = "";
      if (health.mutations_enabled) {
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

      storageCtrls.innerHTML = "";
      if (health.mutations_enabled) {
        const pruneBtn = document.createElement("button");
        pruneBtn.type = "button";
        pruneBtn.textContent = "Prune Incomplete/Orphans (Dry-Run)";
        pruneBtn.addEventListener("click", async () => {
          try {
            const res = await apiRequest("/api/v1/storage/clean", "POST", { action: "prune", dry_run: true });
            storageOut.textContent = JSON.stringify(res, null, 2);
          } catch (err) {
            storageOut.textContent = `Error: ${err.message}`;
          }
        });
        storageCtrls.appendChild(pruneBtn);

        const cleanEngBtn = document.createElement("button");
        cleanEngBtn.type = "button";
        cleanEngBtn.textContent = "Clean Engine Caches (Dry-Run)";
        cleanEngBtn.addEventListener("click", async () => {
          try {
            const res = await apiRequest("/api/v1/storage/clean", "POST", { action: "clean_engines", engines: ["all"], dry_run: true });
            storageOut.textContent = JSON.stringify(res, null, 2);
          } catch (err) {
            storageOut.textContent = `Error: ${err.message}`;
          }
        });
        storageCtrls.appendChild(cleanEngBtn);
      }
      storageOut.textContent = JSON.stringify(storage, null, 2);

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
