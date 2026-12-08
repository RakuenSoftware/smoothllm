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

## Integrating `@rakuensoftware/smoothgui`

Once `@rakuensoftware/smoothgui` is published to the RakuenSoftware npm registry, add it to `dependencies` in `package.json` and replace the plain HTML primitives in `src/App.tsx` with the shared SmoothGUI layout, card, badge, and table components.
