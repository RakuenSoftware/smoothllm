import React, { useEffect, useRef, useState } from "react";
import { BrowserRouter, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import {
  AlertsButton,
  AppShell,
  AuthProvider,
  Badge,
  Button,
  ErrorBoundary,
  I18nProvider,
  LoginPage,
  ThemeToggle,
  ToastProvider,
  UserDropdown,
  useAuth,
} from "@rakuensoftware/smoothgui";
import type { Alert, NavItem } from "@rakuensoftware/smoothgui";
import { api, OperationItem } from "./api";
import { OperationCenterDrawer } from "./components/OperationCenterDrawer";
import { AimeePage } from "./pages/AimeePage";
import { ApiAccessPage } from "./pages/ApiAccessPage";
import { BenchmarksPage } from "./pages/BenchmarksPage";
import { DashboardPage } from "./pages/DashboardPage";
import { DeploymentsPage } from "./pages/DeploymentsPage";
import { EnginesPage } from "./pages/EnginesPage";
import { HardwarePage } from "./pages/HardwarePage";
import { ModelsPage } from "./pages/ModelsPage";
import { SchedulingPage } from "./pages/SchedulingPage";
import {
  DiagnosticsPage,
  NetworkPage,
  PowerPage,
  ProfilesPage,
  TuplesPage,
} from "./pages/SystemPages";

const NAV_ITEMS: NavItem[] = [
  { section: "Overview", route: "/dashboard", label: "Dashboard", icon: "■" },
  { section: "Inference", route: "/models", label: "Models", icon: "▤" },
  { section: "Inference", route: "/deployments", label: "Deployments", icon: "◆" },
  { section: "Inference", route: "/scheduling", label: "Scheduling & Resources", icon: "⇅" },
  { section: "Inference", route: "/engines", label: "Engines", icon: "⊞" },
  { section: "Inference", route: "/aimee", label: "Aimee & Native", icon: "◈" },
  { section: "Inference", route: "/api-access", label: "API Access", icon: "⇤" },
  { section: "Hardware", route: "/hardware", label: "Hardware & Topology", icon: "⊙" },
  { section: "Hardware", route: "/benchmarks", label: "Benchmarks", icon: "⏱" },
  { section: "System", route: "/system/network", label: "Network", icon: "⬡" },
  { section: "System", route: "/system/power", label: "Power & WoL", icon: "⚡\uFE0E" },
  { section: "System", route: "/system/tuples", label: "Tuples & Gate", icon: "★" },
  { section: "System", route: "/system/profiles", label: "TuneD Profiles", icon: "⚙" },
  { section: "System", route: "/system/diagnostics", label: "Diagnostics & Recovery", icon: "⎊" },
];

function AuthenticatedShell(): React.JSX.Element {
  const auth = useAuth();
  const navigate = useNavigate();
  const [mutationsEnabled, setMutationsEnabled] = useState(false);
  const [authRequired, setAuthRequired] = useState(false);
  const [opsOpen, setOpsOpen] = useState(false);
  const [operations, setOperations] = useState<OperationItem[]>([]);
  const opsTriggerRef = useRef<HTMLSpanElement | null>(null);

  const loadMeta = async (): Promise<void> => {
    try {
      const h = await api.health();
      setMutationsEnabled(h.mutations_enabled);
      setAuthRequired(Boolean(h.auth_required));
      if (!h.auth_required || auth.loggedIn) {
        const [me, ops] = await Promise.all([api.authMe(), api.operations()]);
        if (me.csrf_token) {
          api.setCsrfToken(me.csrf_token);
        }
        setOperations(ops.operations);
      }
    } catch {
      // Handled per-view by individual pages
    }
  };

  useEffect(() => {
    void loadMeta();
    let es: EventSource | null = null;
    if (typeof EventSource !== "undefined" && (!authRequired || auth.loggedIn)) {
      try {
        es = new EventSource("/api/v1/events?stream=1&ticks=60&interval=3");
        es.addEventListener("snapshot", (ev: Event) => {
          try {
            const msg = ev as MessageEvent<string>;
            const parsed = JSON.parse(msg.data) as { operations?: OperationItem[] };
            if (Array.isArray(parsed.operations)) {
              setOperations(parsed.operations);
            }
          } catch {
            // Ignore malformed SSE tick; periodic refresh remains active
          }
        });
        es.onerror = () => {
          es?.close();
          es = null;
        };
      } catch {
        es = null;
      }
    }
    const closeStream = (): void => {
      es?.close();
      es = null;
    };
    window.addEventListener("beforeunload", closeStream);
    const timer = window.setInterval(() => {
      void loadMeta();
    }, 10000);
    return () => {
      window.removeEventListener("beforeunload", closeStream);
      closeStream();
      window.clearInterval(timer);
    };
  }, [auth.loggedIn, authRequired]);

  if (authRequired && !auth.loggedIn) {
    return <Navigate to="/login" replace />;
  }

  const failedOps: Alert[] = operations
    .filter((o) => o.state === "failed")
    .map((o) => ({
      id: o.id,
      severity: "error",
      message: `${o.kind}: ${o.error_summary || o.progress_message}`,
      source: "smoothllm-admin",
      device: o.target_id || "host",
      timestamp: o.updated_at,
    }));

  const topBarContent = (
    <div className="sg-topbar-cluster">
      <Badge
        label={mutationsEnabled ? "mutations enabled" : "read-only"}
        variant={mutationsEnabled ? "success" : "warning"}
      />
      <span ref={opsTriggerRef} data-testid="ops-trigger">
        <Button size="sm" onClick={() => setOpsOpen((o) => !o)}>
          Operations ({operations.filter((o) => o.state === "running" || o.state === "queued").length})
        </Button>
      </span>
      <ThemeToggle />
      <AlertsButton
        getAlertCount={async () => ({ count: failedOps.length })}
        getAlerts={async () => failedOps}
        clearAlert={async () => undefined}
      />
      <UserDropdown
        username={auth.username ?? "local"}
        menuItems={[
          { label: "API Access", onClick: () => navigate("/api-access") },
          { divider: true },
          {
            label: "Sign Out",
            variant: "danger",
            onClick: () => {
              auth.logout();
              navigate("/login");
            },
          },
        ]}
      />
    </div>
  );

  return (
    <div style={{ position: "relative", minHeight: "100vh" }}>
      <AppShell
        appName="SmoothLLM"
        appNameShort="SL"
        navItems={NAV_ITEMS}
        topBarContent={topBarContent}
      >
        <ErrorBoundary
          label="SmoothLLMRoute"
          fallback={<div className="sg-banner error">This panel encountered a rendering error. Refresh or switch views.</div>}
        >
          <Routes>
            <Route path="/" element={<Navigate to="/dashboard" replace />} />
            <Route path="/dashboard" element={<DashboardPage />} />
            <Route path="/models" element={<ModelsPage mutationsEnabled={mutationsEnabled} />} />
            <Route path="/deployments" element={<DeploymentsPage mutationsEnabled={mutationsEnabled} />} />
            <Route path="/radiance" element={<Navigate to="/deployments" replace />} />
            <Route path="/scheduling" element={<SchedulingPage mutationsEnabled={mutationsEnabled} />} />
            <Route path="/engines" element={<EnginesPage mutationsEnabled={mutationsEnabled} />} />
            <Route path="/aimee" element={<AimeePage mutationsEnabled={mutationsEnabled} />} />
            <Route path="/api-access" element={<ApiAccessPage mutationsEnabled={mutationsEnabled} />} />
            <Route path="/hardware" element={<HardwarePage />} />
            <Route path="/benchmarks" element={<BenchmarksPage mutationsEnabled={mutationsEnabled} />} />
            <Route path="/system/network" element={<NetworkPage mutationsEnabled={mutationsEnabled} />} />
            <Route path="/system/power" element={<PowerPage mutationsEnabled={mutationsEnabled} />} />
            <Route path="/system/tuples" element={<TuplesPage />} />
            <Route path="/system/profiles" element={<ProfilesPage mutationsEnabled={mutationsEnabled} />} />
            <Route path="/system/diagnostics" element={<DiagnosticsPage />} />
            <Route path="*" element={<Navigate to="/dashboard" replace />} />
          </Routes>
        </ErrorBoundary>
      </AppShell>

      <OperationCenterDrawer
        open={opsOpen}
        onToggle={() => setOpsOpen((o) => !o)}
        operations={operations}
        mutationsEnabled={mutationsEnabled}
        onRefresh={() => void loadMeta()}
        returnFocusRef={opsTriggerRef}
      />
    </div>
  );
}

export function App(): React.JSX.Element {
  return (
    <BrowserRouter>
      <I18nProvider>
        <ToastProvider>
          <AuthProvider
            storagePrefix="smoothllm_"
            appName="SmoothLLM"
            idleTimeoutMs={30 * 60 * 1000}
            onLogin={async (username, password) => {
              const res = await api.login(username, password);
              return { mustChange: res.must_change_password };
            }}
            onLogout={async () => {
              await api.logout();
            }}
            onChangePassword={async (currentPassword, newPassword) => {
              await api.changePassword(currentPassword, newPassword);
            }}
          >
            <Routes>
              <Route
                path="/login"
                element={
                  <LoginPage
                    appName="SmoothLLM"
                    subtitle="Bare-Metal Local Inference Appliance"
                    redirectTo="/dashboard"
                  />
                }
              />
              <Route path="/*" element={<AuthenticatedShell />} />
            </Routes>
          </AuthProvider>
        </ToastProvider>
      </I18nProvider>
    </BrowserRouter>
  );
}
