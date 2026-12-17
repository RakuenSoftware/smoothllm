"""Static contract verification tests for SmoothGUI ecosystem alignment (ADR-0005 & ADR-0007)."""

from __future__ import annotations

import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_SRC = REPO_ROOT / "ui-smoothgui/src"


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

    def test_default_on_aimee_native_checkbox_and_recovery_fallback_label(self) -> None:
        cb = (UI_SRC / "components/AimeeNativeCheckbox.tsx").read_text(encoding="utf-8")
        self.assertIn("Enable Aimee Native", cb)
        self.assertIn("Disclosure", cb)
        self.assertIn("Qwen4 35B A3B", cb)

        fallback = (REPO_ROOT / "ui/index.html").read_text(encoding="utf-8")
        self.assertIn("Emergency Recovery", fallback)
        self.assertIn("SmoothLLM", fallback)


if __name__ == "__main__":
    unittest.main()
