# ADR-0002: Versioned Engine Adapter and Capability Contract

- **Status:** Accepted (2026-12-17, M0)
- **Deciders:** SmoothLLM Platform Engineering
- **Related:** [INFERENCE-PLATFORM.md](../INFERENCE-PLATFORM.md), [M0-AUDIT.md](../M0-AUDIT.md), [ADR-0007](0007-aimee-and-aimee-native-integration.md)

## Context

SmoothLLM manages three first-class native engines with fundamentally different packaging, artifact, and execution models verified in [M0-AUDIT.md](../M0-AUDIT.md):

- **llama.cpp (`v1.2.0`, MIT):** Single `llama-server` binary with `GGML_BACKEND_DL` plugins (`cpu`, `vulkan`, `hip`, `cuda`, `sycl`) consuming GGUF directly.
- **Radiance (`smooth-radiance`, Apache-2.0):** Rakuen's bare-metal Radiance fork (`2.11.0.31`, based on Radiance `2.10.1`) with modular C++20/HIP core, C-ABI `arch/*.so` and target kernel `.so` plugins (`libr3d`, `libv20`), native RAD artifacts, YAML/Fleet config, native `/v1/native/banks`, and `--load-workers`.
- **Strata (`v0.2.33` / engine `0.1.83`, MIT):** Per-model-geometry binaries (`strata-engine`, `strata-q4-lite`, `strata-hy4`, `strata-inkling`, `strata-ling32`) multiplied by mutually exclusive backend builds (`cuda12`, `cuda13`, `hip-rx7900`, `hip-rx9070`, `hip-rx6000`, `hip-halo`, `sycl`, and separate `STRATA_HIP_GFX906` wave64 compat).

In addition, SmoothLLM integrates **Aimee Native (`aimee-native`)** across all three engines (`serve-radiance`, `serve-llamacpp`, `serve-strata`) for the 6 canonical supported models (`gemma4-e2b`, `gemma4-e4b`, `gemma4-12b`, `gemma4-26b`, `qwen3-8-27b`, `qwen4-35b-a3b`), automatically checked ON by default during model install and deployment ([ADR-0007](0007-aimee-and-aimee-native-integration.md)).

The management plane must treat all three engines uniformly in the UI and API without inventing a fourth engine, fabricating memory estimates, silently ignoring unsupported options, or clobbering existing Radiance deployments.

## Decision

### 1. Small Trusted, Version-Specific Adapter Interface (`smoothllm.adapters`)

Every managed engine implements a typed Python ABC (`EngineAdapter`, contract `adapter_api_version = 1`) registered in `EngineRegistry`:

```python
class EngineAdapter(Protocol):
    engine_id: Literal["llamacpp", "radiance", "strata"]
    adapter_api_version: int

    def probe_installation(self, host: HostInventory) -> InstallationReport: ...
    def describe_capabilities(self, install: InstallationReport, host: HostInventory) -> CapabilityMatrix: ...
    def inspect_model(self, model: ModelRecord, install: InstallationReport) -> ModelCompatibility: ...
    def estimate_resources(self, intent: DeploymentIntent, model: ModelRecord, host: HostInventory) -> ResourcePlan: ...
    def validate_and_render(self, intent: DeploymentIntent, plan: ResourcePlan) -> RenderedLaunchSpec: ...
    def prepare_artifact(self, req: ArtifactPrepRequest, progress: ProgressSink) -> ArtifactResult: ...
    def probe_runtime(self, instance: RuntimeInstance) -> RuntimeTelemetry: ...
```

### 2. Four-Tier Qualification Distinction

Every `CapabilityMatrix` and `ModelCompatibility` entry MUST tag each `(engine, version, backend, device_arch, model_arch, feature)` tuple (including `aimee_native` bridge support) with its exact verification tier rather than conflating upstream documentation with bare-metal qualification:

1. `upstream_supported`: documented or implemented in pinned upstream source.
2. `package_built`: compiled and present in the installed SmoothAPT package/plugin set (e.g. `libv20.so` installed, `strata-q4-lite-hip-rx7900` installed, or `smoothllm-aimee-native` installed).
3. `software_verified`: passed unit/mock/CI or LXC smoke tests.
4. `physically_qualified`: passed SmoothLLM bare-metal qualification gate on a matching hardware/runtime tuple manifest (`tuples/*.json`).

Capability records are cached in SQLite (`capabilities_cache`) keyed by `(engine_id, binary_sha256, plugin_manifest_hash, runtime_tuple_hash)` and invalidated immediately on package, driver, or kernel changes.

### 3. Strict Validation, No Silent Approximations, and Safe Launch Rendering

- **Non-mutating preview (`dry_run`):** `estimate_resources()` and `validate_and_render()` perform zero host mutations and return:
  - Per-device byte breakdowns (`weights`, `resident_experts`, `kv_cache`, `indexer_cache`, `recurrent_state`, `draft_mtp`, `native_bank_cache`, `scratch_comm`, `overhead_reserve`, `host_ram`, `staging_disk`).
  - Explicit `estimate_confidence` (`measured_metadata | analytical | unknown`). Unknown components MUST be flagged or conservatively rejected, never silently zeroed.
  - Exact `effective_config` and native CLI argv / rendered config preview (including `ram_banks`, unit-scoped env vars, and any `aimee-native` engine flags and sidecar launch spec) for display in the GUI.
- **No silent option drop:** Any field in `DeploymentIntent` (context per slot `max_tokens_per_seq`, concurrent slots `max_num_seqs`, KV dtype, quantization, speculative method, device pool, `ram_banks` in `1..64`, `aimee_native` enablement/policy, backend-specific options) that the target engine or installed binary does not support MUST return a structured validation error explaining why and listing legal alternatives.
- **No shell interpolation:** `RenderedLaunchSpec` emits an explicit `argv: list[str]`, allowlisted environment map (including unit-scoped `SMOOTHLLM_RAM_BANKS`, `SMOOTHLLM_RAM_WORKERS`, `OMP_PROC_BIND=spread`, `OMP_PLACES=cores`, and `/opt/smoothllm/therock` paths), validated config file bytes, health probe URL, systemd template parameters (`smoothllm-deploy@<id>.service`), and optional bound `aimee-native` bridge spec (`smoothllm-aimee-native@<id>.service`).

### 4. Engine-Specific Contract Rules (Including `aimee-native` Hooks)

- **`inspect_model()` Aimee Native matching:** All three adapters inspect checkpoint architecture/topology metadata against the installed `smoothllm-aimee-native` `SUPPORTED_MODELS` manifest (`gemma4-e2b`, `gemma4-e4b`, `gemma4-12b`, `gemma4-26b`, `qwen3-8-27b`, `qwen4-35b-a3b`), returning `aimee_native_supported: bool`, `aimee_native_adapter_id: str | None`, `aimee_native_default_enabled: bool` (`True` whenever supported and `smoothllm-aimee-native` is installed), and `aimee_native_qualification_tier`.
- **llama.cpp adapter:**
  - Discovers installed `libggml-*.so` backend plugins under `/usr/lib/smoothllm/llamacpp/`; parses GGUF headers directly (pure Python stdlib reader) to compute exact tensor/KV dimensions; maps per-slot context explicitly (`-c = max_tokens_per_seq * max_num_seqs` displayed clearly alongside per-slot context so operators never confuse total vs. per-slot context).
  - When `aimee_native.enabled` is true, injects `--slot-save-path /var/lib/smoothllm/aimee-native/slots/<id>` and emits the bound `aimee-native serve-llamacpp` sidecar spec with disk budget accounting for up to 8 LRU `.bin` slot snapshots.
- **Radiance adapter & legacy migration:**
  - Replaces the single-model regex limitation in `src/smoothllm/radiance.py` with full structured multi-model YAML awareness while keeping `/api/v1/radiance` and `/api/v1/radiance/{configure,service}` backward-compatible during M2.
  - Detects existing unmanaged `/etc/smoothllm/radiance.yaml` and `radiance.service` (including custom drop-ins such as `.252`'s `/run/radiance-ngram` launcher and `aimee-native-radiance.service`) and surfaces an explicit **Adopt / Import** workflow with automatic config snapshot before any write, never silently overwriting sibling models or external drop-ins.
  - Tracks installed `arch/*.so` and kernel plugins (`libr3d`, `libv20`, `libhalo`, etc.) per GPU PCI BDF.
  - When `aimee_native.enabled` is true, automatically injects `prefix-cache-mib` (1024–4096 MiB scaled by model tier) plus `prefix-resume: nearest`, `checkpoint-policy: tip-only`, and `checkpoint-slots: 32` for hybrid Attention + Gated DeltaNet models (`qwen3-8-27b`, `qwen4-35b-a3b`), and emits the `aimee-native serve-radiance` bridge spec.
- **Strata adapter:**
  - Maps model architecture + quantization to the exact required geometry binary (`strata-engine` for `flash_next`, `strata-q4-lite`, `strata-hy4`, `strata-inkling`, `strata-ling32`) and backend build (`cuda12`, `cuda13`, `hip-rx7900`, `hip-rx9070`, `hip-rx6000`, `hip-halo`, `sycl`, `hip-gfx906`).
  - Explicitly enforces upstream CMake invariants: refuses NVIDIA GPUs `< sm_80`, refuses unsupported model geometries if the corresponding binary package is not installed (offering SmoothAPT install), and refuses single-instance mixed `gfx906` + `gfx1100` plans because `STRATA_HIP_GFX906` and `STRATA_ENABLE_HIP` are mutually exclusive builds.
  - When `aimee_native.enabled` is true, enables Strata memory/disk prefix caching and emits the bound `aimee-native serve-strata` sidecar spec.

## Consequences

- Adding a new model geometry in Strata, a new kernel plugin in Radiance, or a newly supported model in `aimee-native` requires only updating versioned adapter/package manifests rather than changing core scheduling or GUI logic.
- Existing `.252` production Radiance + `aimee-native-radiance` setups remain safe during upgrade and can adopt managed lifecycle incrementally.
- Pure-Python GGUF/RAD/Strata metadata inspection keeps `smoothllm-admin` dependency-free and fast during interactive GUI validation.

## Verification

- Contract test suite (`tests/test_adapters.py`) validates all three adapters against golden fixtures for installation detection, capability tiers, GGUF/RAD/Strata memory planning, illegal option rejection (including Strata mixed `gfx906` + `gfx1100` and `< sm_80`), automatic default-on `aimee-native` detection and flag injection across all 6 supported models, safe argv generation, and non-destructive multi-model Radiance adoption.
