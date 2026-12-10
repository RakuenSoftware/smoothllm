# SmoothLLM SmoothGUI Admin Frontend (Milestone 0.4 Scaffold)

Typed React + TypeScript frontend scaffold consuming the `smoothllm-admin` OpenAPI 3.1 API (`docs/ADMIN-API.openapi.json`).

## Local Development

1. Start the local `smoothllm-admin` backend from the repository root:
   ```bash
   make admin-dev
   ```
2. Install dependencies and start Vite (proxies `/api/v1/*` to `http://127.0.0.1:8420`):
   ```bash
   cd ui-smoothgui
   npm install
   npm run dev
   ```

## `@rakuensoftware/smoothgui` Integration

`ui-smoothgui` consumes the vendored `@rakuensoftware/smoothgui` (`0.13.0`) package from `vendor/rakuensoftware-smoothgui-0.13.0.tgz` (matching SmoothNAS's `tierd-ui` pattern), importing `@rakuensoftware/smoothgui/styles` and the shared `ThemeToggle`, `Badge`, `Switch`, `PageHeader`, and `Disclosure` components.
