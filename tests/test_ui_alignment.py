"""Static contract verification tests for SmoothGUI ecosystem alignment (ADR-0005 & ADR-0007)."""

from __future__ import annotations

import re
import tarfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_SRC = REPO_ROOT / "ui-smoothgui/src"
VENDOR_TGZ = REPO_ROOT / "ui-smoothgui/vendor/rakuensoftware-smoothgui-0.13.0.tgz"

_SMOOTHGUI_PROPS: dict[str, set[str]] = {
    "AppShell": {"appName", "appNameShort", "navItems", "topBarContent", "belowTopBar", "children"},
    "Badge": {"label", "variant"},
    "Button": {
        "variant",
        "size",
        "loading",
        "busy",
        "disabled",
        "style",
        "className",
        "children",
        "onClick",
        "type",
        "title",
        "aria-label",
        "aria-busy",
    },
    "ConfirmDialog": {
        "visible",
        "title",
        "message",
        "confirmText",
        "confirmClass",
        "onConfirm",
        "onCancel",
    },
    "DataTable": {"columns", "rows", "rowKey", "onRowClick", "empty"},
    "DiffViewer": {"diff", "maxHeight"},
    "Disclosure": {"summary", "children", "defaultOpen", "accent", "maxBodyHeight", "bodyStyle"},
    "Drawer": {
        "open",
        "onToggle",
        "title",
        "closedLabel",
        "badge",
        "alert",
        "subtitle",
        "side",
        "width",
        "children",
    },
    "EmptyState": {"message", "icon", "action", "inline"},
    "ErrorBoundary": {"children", "fallback", "onError", "label"},
    "Field": {"label", "help", "hint", "required", "children"},
    "ForcedPasswordChange": {"appName", "onChangePassword", "onComplete"},
    "KeyValue": {"label", "value", "mono"},
    "LoginPage": {"appName", "subtitle", "redirectTo"},
    "Modal": {"open", "onClose", "title", "headerExtra", "footer", "size", "children"},
    "PageHeader": {"title", "count", "actions", "status"},
    "Panel": {"title", "count", "children"},
    "StatusDot": {"status", "color", "label"},
    "Switch": {"checked", "onChange", "disabled", "label", "ariaLabel"},
    "Tabs": {"options", "value", "onChange", "size", "ariaLabel"},
    "ThemeToggle": {"label", "defaultTheme", "storageKey"},
    "UserDropdown": {"username", "menuItems", "onOpen", "onClose"},
    "AlertsButton": {"getAlertCount", "getAlerts", "clearAlert", "pollIntervalMs", "onOpen", "onClose"},
    "AuthProvider": {
        "storagePrefix",
        "idleTimeoutMs",
        "onLogin",
        "onLogout",
        "onChangePassword",
        "appName",
        "children",
    },
    "I18nProvider": {"children", "language", "defaultLanguage", "translations", "onLanguageChange"},
    "ToastProvider": {"children"},
}

_BADGE_VARIANTS = {"success", "error", "warning", "running", "info", "neutral"}
_STATUS_DOT_VALUES = {"ok", "warn", "down", "idle"}
_BUTTON_VARIANTS = {"default", "primary", "danger", "ghost"}


class TestSmoothGUIAlignment(unittest.TestCase):
    def test_duplicated_root_tokens_removed_from_css(self) -> None:
        css = (UI_SRC / "smoothgui.css").read_text(encoding="utf-8")
        self.assertNotIn(":root {", css)
        self.assertNotIn("--sg-primary:", css)

    def test_app_uses_shared_smoothgui_providers_and_all_14_routes(self) -> None:
        app = (UI_SRC / "App.tsx").read_text(encoding="utf-8")
        for symbol in (
            "BrowserRouter",
            "I18nProvider",
            "ToastProvider",
            "AuthProvider",
            "AppShell",
            "LoginPage",
            "ThemeToggle",
            "AlertsButton",
            "UserDropdown",
            "ErrorBoundary",
            "OperationCenterDrawer",
        ):
            self.assertIn(symbol, app)

        # Must NOT contain raw Bearer token input box in the top bar
        self.assertNotIn('placeholder="Bearer token"', app)

        for route in (
            "/dashboard",
            "/models",
            "/deployments",
            "/radiance",
            "/scheduling",
            "/engines",
            "/aimee",
            "/api-access",
            "/hardware",
            "/benchmarks",
            "/system/network",
            "/system/power",
            "/system/tuples",
            "/system/profiles",
            "/system/diagnostics",
        ):
            self.assertIn(f'"{route}"', app)

    def test_api_client_uses_cookie_sessions_and_csrf_header(self) -> None:
        api_ts = (UI_SRC / "api.ts").read_text(encoding="utf-8")
        self.assertIn('credentials: "same-origin"', api_ts)
        self.assertIn("X-SmoothLLM-CSRF", api_ts)
        self.assertIn("/api/v1/auth/login", api_ts)
        self.assertIn("/api/v1/deployments/preview", api_ts)
        self.assertIn("/api/v1/aimee/enrollment", api_ts)
        self.assertIn("/api/v1/aimee/service", api_ts)
        self.assertIn("/api/v1/hardware/heterogeneous-amd/plan", api_ts)

    def test_default_on_aimee_native_checkbox_and_recovery_fallback_label(self) -> None:
        cb = (UI_SRC / "components/AimeeNativeCheckbox.tsx").read_text(encoding="utf-8")
        self.assertIn("Enable Aimee Native", cb)
        self.assertIn("Disclosure", cb)
        self.assertIn("Qwen4 35B A3B", cb)

        fallback = (REPO_ROOT / "ui/index.html").read_text(encoding="utf-8")
        self.assertIn("Emergency Recovery", fallback)
        self.assertIn("SmoothLLM", fallback)
        self.assertIn('href="./style.css"', fallback)
        self.assertIn('src="./app.js"', fallback)

    def test_all_tsx_imports_and_props_match_vendored_smoothgui_0_13_0_dts(self) -> None:
        self.assertTrue(VENDOR_TGZ.is_file(), "vendored smoothgui 0.13.0 tarball missing")
        with tarfile.open(VENDOR_TGZ, "r:gz") as tf:
            index_dts = tf.extractfile("package/dist/index.d.ts").read().decode("utf-8")  # type: ignore[union-attr]

        exported_symbols = set(re.findall(r"\b(?:as\s+|function\s+|const\s+|type\s+)([A-Za-z0-9_]+)", index_dts))
        for m in re.finditer(r"export\s+(?:type\s+)?\{([^}]+)\}", index_dts):
            for part in m.group(1).split(","):
                words = part.strip().split()
                if words:
                    exported_symbols.add(words[-1])

        errors: list[str] = []
        for tsx in sorted(UI_SRC.rglob("*.tsx")):
            txt = tsx.read_text(encoding="utf-8")
            # Validate imported symbols exist in vendored SmoothGUI index.d.ts
            for imp in re.finditer(
                r'import\s+(?:type\s+)?\{([^}]+)\}\s+from\s+"@rakuensoftware/smoothgui"', txt, re.S
            ):
                for raw_sym in imp.group(1).split(","):
                    sym = raw_sym.strip().split(" as ")[0].strip()
                    if sym and sym not in exported_symbols:
                        errors.append(f"{tsx.name}: unknown SmoothGUI export '{sym}'")

            # Validate JSX props and literal enum variants against SmoothGUI 0.13.0 declarations
            for comp, allowed in _SMOOTHGUI_PROPS.items():
                for m in re.finditer(rf"<{comp}\b", txt):
                    i = m.end()
                    depth = 0
                    in_str: str | None = None
                    while i < len(txt):
                        c = txt[i]
                        if in_str:
                            if c == "\\" and i + 1 < len(txt):
                                i += 2
                                continue
                            if c == in_str:
                                in_str = None
                        else:
                            if c in "\"'`":
                                in_str = c
                            elif c == "{":
                                depth += 1
                            elif c == "}":
                                depth -= 1
                            elif c == ">" and depth == 0:
                                break
                        i += 1
                    tag_body = txt[m.end() : i]
                    ln = txt[: m.start()].count("\n") + 1
                    cleaned: list[str] = []
                    d = 0
                    s: str | None = None
                    j = 0
                    while j < len(tag_body):
                        c = tag_body[j]
                        if s:
                            if c == "\\":
                                j += 2
                                continue
                            if c == s:
                                s = None
                            cleaned.append(" ")
                        else:
                            if c in "\"'`":
                                s = c
                                cleaned.append(" ")
                            elif c == "{":
                                d += 1
                                cleaned.append(" ")
                            elif c == "}":
                                d -= 1
                                cleaned.append(" ")
                            elif d == 0:
                                cleaned.append(c)
                            else:
                                cleaned.append(" ")
                        j += 1
                    for prop in re.findall(r"\b([A-Za-z_][A-Za-z0-9_-]*)\s*(?:=|(?=\s|/|$))", "".join(cleaned)):
                        if prop == "key":
                            continue
                        if prop not in allowed:
                            errors.append(f"{tsx.name}:{ln} <{comp} {prop}=...> invalid for SmoothGUI 0.13.0")
                    if comp == "Badge":
                        for vm in re.finditer(r'variant\s*=\s*"([^"]+)"', tag_body):
                            if vm.group(1) not in _BADGE_VARIANTS:
                                errors.append(f"{tsx.name}:{ln} invalid Badge variant {vm.group(1)!r}")
                    elif comp == "StatusDot":
                        for vm in re.finditer(r'status\s*=\s*"([^"]+)"', tag_body):
                            if vm.group(1) not in _STATUS_DOT_VALUES:
                                errors.append(f"{tsx.name}:{ln} invalid StatusDot status {vm.group(1)!r}")
                    elif comp == "Button":
                        for vm in re.finditer(r'variant\s*=\s*"([^"]+)"', tag_body):
                            if vm.group(1) not in _BUTTON_VARIANTS:
                                errors.append(f"{tsx.name}:{ln} invalid Button variant {vm.group(1)!r}")

            # ADR-0005: never use blocking window.confirm()
            self.assertNotIn("window.confirm", txt, f"{tsx.name} must use ConfirmDialog, not window.confirm")

        self.assertEqual(errors, [], "\n".join(errors))


    def test_deployments_edit_power_telemetry_and_diagnostics_tabs(self) -> None:
        dep_tsx = (UI_SRC / "pages/DeploymentsPage.tsx").read_text(encoding="utf-8")
        self.assertIn("updateDeployment", dep_tsx)
        self.assertIn("loadForEdit", dep_tsx)

        sys_tsx = (UI_SRC / "pages/SystemPages.tsx").read_text(encoding="utf-8")
        self.assertIn("Per-GPU PCI BDF Telemetry", sys_tsx)
        self.assertIn("rollbackPlan", sys_tsx)
        self.assertIn("<Tabs", sys_tsx)

        api_ts = (UI_SRC / "api.ts").read_text(encoding="utf-8")
        self.assertIn("updateDeployment(", api_ts)

    def test_no_unused_named_imports_in_ui_tsx_files(self) -> None:
        unused: list[str] = []
        for tsx in sorted(UI_SRC.rglob("*.tsx")):
            txt = tsx.read_text(encoding="utf-8")
            for imp in re.finditer(r'import\s+(?:type\s+)?\{([^}]+)\}\s+from\s+"[^"]+"', txt, re.S):
                body_after = txt[: imp.start()] + txt[imp.end() :]
                for raw in imp.group(1).split(","):
                    part = raw.strip()
                    if not part:
                        continue
                    local = part.split(" as ")[-1].strip()
                    if local and not re.search(rf"\b{re.escape(local)}\b", body_after):
                        unused.append(f"{tsx.name}: unused import '{local}'")
        self.assertEqual(unused, [], "\n".join(unused))


    def test_pr56_end_to_end_gui_workflows_wired(self) -> None:
        self.assertIn("EventSource", (UI_SRC / "App.tsx").read_text(encoding="utf-8"))
        models_tsx = (UI_SRC / "pages/ModelsPage.tsx").read_text(encoding="utf-8")
        self.assertIn("Prepare RAD", models_tsx)
        self.assertNotIn("Prepare Strata", models_tsx)
        self.assertIn("modelCompatibility", models_tsx)
        self.assertIn("async: true", models_tsx)

        dep_tsx = (UI_SRC / "pages/DeploymentsPage.tsx").read_text(encoding="utf-8")
        for sym in ("restartDeployment", "cloneDeployment", "deploymentLogs", "mutexGroup", "LogViewer"):
            self.assertIn(sym, dep_tsx)

        eng_tsx = (UI_SRC / "pages/EnginesPage.tsx").read_text(encoding="utf-8")
        self.assertIn("rollbackEnginePackages", eng_tsx)
        self.assertIn("package_snapshots", eng_tsx)

        api_access_tsx = (UI_SRC / "pages/ApiAccessPage.tsx").read_text(encoding="utf-8")
        self.assertIn("testGatewayEndpoint", api_access_tsx)
        self.assertIn("X-Aimee-Persona", api_access_tsx)

        bench_tsx = (UI_SRC / "pages/BenchmarksPage.tsx").read_text(encoding="utf-8")
        for sym in ("benchmarkDetail", "recordBenchmark", "runBenchmark", "candidateCols"):
            self.assertIn(sym, bench_tsx)

        hw_tsx = (UI_SRC / "pages/HardwarePage.tsx").read_text(encoding="utf-8")
        self.assertIn("evaluateHeterogeneousAmdGate", hw_tsx)

        sys_tsx = (UI_SRC / "pages/SystemPages.tsx").read_text(encoding="utf-8")
        self.assertIn("recommendTuples", sys_tsx)


if __name__ == "__main__":
    unittest.main()
