"""Model and inference-engine artifact discovery and safe cleanup.

Makes it easy to find every model and inference-engine cache/leftover on a
SmoothLLM host and remove them cleanly without hunting across directories:

- Models: Hugging Face Hub, Ollama (with shared-blob reference counting),
  LM Studio, llama.cpp, and local GGUF (including multi-part shards) /
  safetensors directories.
- Inference engines & GPU caches: vLLM, Ollama, llama.cpp, SGLang, LM Studio,
  PyTorch/Inductor, Triton, ROCm (MIOpen/comgr/rocBLAS), CUDA ComputeCache,
  Mesa/Vulkan shader caches, Hugging Face xet/locks, and pip/uv wheel caches.

All destructive operations default to dry-run (`apply=False`) and refuse to
clean artifacts belonging to a currently running engine unless `force=True`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Multi-part GGUF shard pattern: e.g. model-Q4_K_M-00001-of-00004.gguf
_GGUF_SHARD_RE = re.compile(r"^(?P<base>.+)-(?P<part>\d{5})-of-(?P<total>\d{5})\.gguf$", re.IGNORECASE)

# Process name patterns used to guard active inference engines during cleanup.
ENGINE_PROCESS_PATTERNS: dict[str, tuple[str, ...]] = {
    "vllm": ("vllm",),
    "ollama": ("ollama",),
    "llamacpp": ("llama-server", "llama-cli", "llama-bench", "llama-run"),
    "sglang": ("sglang",),
    "lmstudio": ("lm-studio", "lms"),
    "pytorch": ("vllm", "sglang", "python"),
    "triton": ("vllm", "sglang"),
    "rocm": ("vllm", "ollama", "llama-server", "sglang"),
    "cuda": ("vllm", "ollama", "llama-server", "sglang"),
}


def format_bytes(num_bytes: int) -> str:
    """Format a byte count into a concise human-readable string."""
    value = float(max(0, num_bytes))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024.0 or unit == "TiB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{num_bytes} B"


def _path_size_bytes(path: Path) -> int:
    """Calculate total size of a file or directory without following symlinks."""
    try:
        if path.is_symlink():
            return 0
        if path.is_file():
            return path.stat().st_size
        if not path.is_dir():
            return 0
    except OSError:
        return 0

    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for fname in files:
            fpath = Path(root) / fname
            try:
                if not fpath.is_symlink():
                    total += fpath.stat().st_size
            except OSError:
                continue
    return total


def _mtime_utc(path: Path) -> str | None:
    try:
        ts = path.stat().st_mtime
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    except OSError:
        return None


def _short_id(prefix: str, key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}:{digest}"


def _detect_running_engines(proc_root: Path = Path("/proc")) -> dict[str, list[dict[str, Any]]]:
    """Inspect /proc/*/cmdline for running inference engine processes."""
    active: dict[str, list[dict[str, Any]]] = {}
    if not proc_root.is_dir():
        return active
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if not raw:
            continue
        cmdline = " ".join(part.decode("utf-8", errors="replace") for part in raw.split(b"\x00") if part)
        lower = cmdline.lower()
        # Ignore our own CLI invocations.
        if "smoothllm" in lower:
            continue
        for engine, patterns in ENGINE_PROCESS_PATTERNS.items():
            if any(pat in lower for pat in patterns):
                active.setdefault(engine, []).append({"pid": int(entry.name), "cmdline": cmdline[:160]})
    return active


def _resolve_home(home: Path | None) -> Path:
    return (home or Path.home()).expanduser()


def _hf_hub_dirs(home: Path, extra_dirs: list[Path] | None = None) -> list[Path]:
    candidates: list[Path] = []
    env_hub = os.environ.get("HF_HUB_CACHE")
    env_home = os.environ.get("HF_HOME")
    if env_hub:
        candidates.append(Path(env_hub).expanduser())
    if env_home:
        candidates.append(Path(env_home).expanduser() / "hub")
    candidates.extend(
        [
            home / ".cache" / "huggingface" / "hub",
            Path("/var/lib/smoothllm/models/huggingface/hub"),
        ]
    )
    if extra_dirs:
        for d in extra_dirs:
            if (d / "hub").is_dir():
                candidates.append(d / "hub")
            candidates.append(d)
    seen: set[Path] = set()
    unique: list[Path] = []
    for c in candidates:
        resolved = c.resolve() if c.exists() else c
        if resolved not in seen and c.is_dir():
            seen.add(resolved)
            unique.append(c)
    return unique


def _ollama_models_dirs(home: Path, extra_dirs: list[Path] | None = None) -> list[Path]:
    candidates: list[Path] = []
    env_ollama = os.environ.get("OLLAMA_MODELS")
    if env_ollama:
        candidates.append(Path(env_ollama).expanduser())
    candidates.extend(
        [
            home / ".ollama" / "models",
            Path("/usr/share/ollama/.ollama/models"),
            Path("/var/lib/ollama/.ollama/models"),
        ]
    )
    if extra_dirs:
        candidates.extend(extra_dirs)
    seen: set[Path] = set()
    unique: list[Path] = []
    for c in candidates:
        if (c / "manifests").is_dir() or (c / "blobs").is_dir():
            resolved = c.resolve()
            if resolved not in seen:
                seen.add(resolved)
                unique.append(c)
    return unique


def _scan_hf_hub(hub_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    models: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    for entry in sorted(hub_dir.iterdir()):
        if not entry.is_dir() or not entry.name.startswith("models--"):
            continue
        parts = entry.name.split("--")[1:]
        repo_name = "/".join(parts) if parts else entry.name
        size_bytes = _path_size_bytes(entry)
        blobs_dir = entry / "blobs"
        incomplete_files: list[Path] = []
        if blobs_dir.is_dir():
            for blob in sorted(blobs_dir.glob("*.incomplete")):
                if blob.is_file():
                    incomplete_files.append(blob)
                    incomplete.append(
                        {
                            "source": "huggingface",
                            "kind": "incomplete-download",
                            "model": repo_name,
                            "path": str(blob),
                            "size_bytes": _path_size_bytes(blob),
                            "size_human": format_bytes(_path_size_bytes(blob)),
                        }
                    )
        locks_dir = hub_dir / ".locks" / entry.name
        rm_paths = [str(entry)]
        if locks_dir.exists():
            rm_paths.append(str(locks_dir))
        models.append(
            {
                "id": _short_id("hf", str(entry.resolve())),
                "name": repo_name,
                "source": "huggingface",
                "format": "hf-snapshot",
                "size_bytes": size_bytes,
                "size_human": format_bytes(size_bytes),
                "path": str(entry),
                "paths": rm_paths,
                "modified_utc": _mtime_utc(entry),
                "incomplete": bool(incomplete_files),
            }
        )
    return models, incomplete


def _parse_ollama_manifest_digests(manifest_path: Path) -> set[str]:
    digests: set[str] = set()
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return digests
    config = data.get("config")
    if isinstance(config, dict) and isinstance(config.get("digest"), str):
        digests.add(config["digest"])
    for layer in data.get("layers", []):
        if isinstance(layer, dict) and isinstance(layer.get("digest"), str):
            digests.add(layer["digest"])
    return digests


def _digest_to_blob_name(digest: str) -> str:
    return digest.replace(":", "-")


def _scan_ollama_store(models_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    models: list[dict[str, Any]] = []
    orphans_and_partials: list[dict[str, Any]] = []
    manifests_dir = models_dir / "manifests"
    blobs_dir = models_dir / "blobs"

    referenced_blobs: set[str] = set()
    if manifests_dir.is_dir():
        for manifest_path in sorted(manifests_dir.rglob("*")):
            if not manifest_path.is_file():
                continue
            rel = manifest_path.relative_to(manifests_dir)
            parts = rel.parts
            # Typical layout: registry.ollama.ai/library/<model>/<tag>
            if len(parts) >= 3 and parts[1] == "library":
                name = f"{'/'.join(parts[2:-1])}:{parts[-1]}"
            elif len(parts) >= 2:
                name = f"{'/'.join(parts[:-1])}:{parts[-1]}"
            else:
                name = manifest_path.name

            digests = _parse_ollama_manifest_digests(manifest_path)
            blob_names = sorted(_digest_to_blob_name(d) for d in digests)
            referenced_blobs.update(blob_names)

            total_bytes = _path_size_bytes(manifest_path)
            blob_paths: list[str] = []
            for bname in blob_names:
                bpath = blobs_dir / bname
                if bpath.is_file():
                    total_bytes += _path_size_bytes(bpath)
                    blob_paths.append(str(bpath))

            models.append(
                {
                    "id": _short_id("ollama", str(manifest_path.resolve())),
                    "name": name,
                    "source": "ollama",
                    "format": "ollama",
                    "size_bytes": total_bytes,
                    "size_human": format_bytes(total_bytes),
                    "path": str(manifest_path),
                    "paths": [str(manifest_path)],
                    "store_dir": str(models_dir),
                    "blob_names": blob_names,
                    "blob_paths": blob_paths,
                    "modified_utc": _mtime_utc(manifest_path),
                    "incomplete": False,
                }
            )

    if blobs_dir.is_dir():
        for blob in sorted(blobs_dir.iterdir()):
            if not blob.is_file():
                continue
            if "-partial" in blob.name or blob.name.endswith(".incomplete"):
                size = _path_size_bytes(blob)
                orphans_and_partials.append(
                    {
                        "source": "ollama",
                        "kind": "incomplete-download",
                        "model": None,
                        "path": str(blob),
                        "size_bytes": size,
                        "size_human": format_bytes(size),
                    }
                )
            elif blob.name.startswith("sha256-") and blob.name not in referenced_blobs:
                size = _path_size_bytes(blob)
                orphans_and_partials.append(
                    {
                        "source": "ollama",
                        "kind": "orphaned-blob",
                        "model": None,
                        "path": str(blob),
                        "size_bytes": size,
                        "size_human": format_bytes(size),
                    }
                )

    return models, orphans_and_partials


def _scan_local_model_dir(root_dir: Path, source: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    models: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    if not root_dir.is_dir():
        return models, incomplete

    # Track directories already accounted for as safetensors model directories.
    safetensors_dirs: set[Path] = set()
    gguf_shards: dict[tuple[Path, str], list[Path]] = {}
    standalone_gguf: list[Path] = []

    for cur_root, dirs, files in os.walk(root_dir, followlinks=False):
        cur_path = Path(cur_root)
        # Skip Hugging Face hub and Ollama internal layouts if nested inside a shared models root.
        dirs[:] = [
            d
            for d in sorted(dirs)
            if not d.startswith("models--") and d not in (".locks", "blobs", "manifests", ".git")
        ]

        has_safetensors = any(f.endswith(".safetensors") for f in files)
        has_config = "config.json" in files
        if has_safetensors and has_config:
            safetensors_dirs.add(cur_path)
            dirs[:] = []  # Don't descend into model subdir
            continue

        for fname in sorted(files):
            fpath = cur_path / fname
            if fname.endswith((".incomplete", ".part", ".tmp")):
                size = _path_size_bytes(fpath)
                incomplete.append(
                    {
                        "source": source,
                        "kind": "incomplete-download",
                        "model": fname,
                        "path": str(fpath),
                        "size_bytes": size,
                        "size_human": format_bytes(size),
                    }
                )
                continue
            if fname.lower().endswith(".gguf"):
                match = _GGUF_SHARD_RE.match(fname)
                if match:
                    key = (cur_path, match.group("base"))
                    gguf_shards.setdefault(key, []).append(fpath)
                else:
                    standalone_gguf.append(fpath)

    for sdir in sorted(safetensors_dirs):
        size = _path_size_bytes(sdir)
        rel_name = str(sdir.relative_to(root_dir)) if sdir != root_dir else sdir.name
        models.append(
            {
                "id": _short_id(source, str(sdir.resolve())),
                "name": rel_name,
                "source": source,
                "format": "safetensors",
                "size_bytes": size,
                "size_human": format_bytes(size),
                "path": str(sdir),
                "paths": [str(sdir)],
                "modified_utc": _mtime_utc(sdir),
                "incomplete": False,
            }
        )

    for (parent, base), shard_paths in sorted(gguf_shards.items()):
        shard_paths = sorted(shard_paths)
        size = sum(_path_size_bytes(p) for p in shard_paths)
        rel_base = str((parent / f"{base}.gguf").relative_to(root_dir))
        models.append(
            {
                "id": _short_id(source, str((parent / base).resolve())),
                "name": f"{rel_base} ({len(shard_paths)} shards)",
                "source": source,
                "format": "gguf-sharded",
                "size_bytes": size,
                "size_human": format_bytes(size),
                "path": str(shard_paths[0]),
                "paths": [str(p) for p in shard_paths],
                "modified_utc": _mtime_utc(shard_paths[0]),
                "incomplete": False,
            }
        )

    for gpath in sorted(standalone_gguf):
        size = _path_size_bytes(gpath)
        rel_name = str(gpath.relative_to(root_dir))
        models.append(
            {
                "id": _short_id(source, str(gpath.resolve())),
                "name": rel_name,
                "source": source,
                "format": "gguf",
                "size_bytes": size,
                "size_human": format_bytes(size),
                "path": str(gpath),
                "paths": [str(gpath)],
                "modified_utc": _mtime_utc(gpath),
                "incomplete": False,
            }
        )

    return models, incomplete


def discover_models(
    *,
    extra_dirs: list[Path] | None = None,
    source_filter: str | None = None,
    home: Path | None = None,
    include_system_paths: bool = True,
) -> dict[str, Any]:
    """Discover models across Hugging Face, Ollama, LM Studio, llama.cpp, and local dirs."""
    user_home = _resolve_home(home)
    models: list[dict[str, Any]] = []
    prunable: list[dict[str, Any]] = []
    scanned_roots: list[str] = []

    # 1. Hugging Face Hub
    hf_dirs = _hf_hub_dirs(user_home, extra_dirs=extra_dirs) if include_system_paths else []
    if not include_system_paths:
        cand = user_home / ".cache" / "huggingface" / "hub"
        if cand.is_dir():
            hf_dirs.append(cand)
        if extra_dirs:
            for d in extra_dirs:
                if (d / "hub").is_dir():
                    hf_dirs.append(d / "hub")
                elif d.is_dir() and any(p.name.startswith("models--") for p in d.iterdir()):
                    hf_dirs.append(d)
    for hdir in hf_dirs:
        scanned_roots.append(str(hdir))
        m, inc = _scan_hf_hub(hdir)
        models.extend(m)
        prunable.extend(inc)

    # 2. Ollama
    ollama_dirs = _ollama_models_dirs(user_home, extra_dirs=extra_dirs) if include_system_paths else []
    if not include_system_paths:
        cand = user_home / ".ollama" / "models"
        if (cand / "manifests").is_dir() or (cand / "blobs").is_dir():
            ollama_dirs.append(cand)
        if extra_dirs:
            for d in extra_dirs:
                if (d / "manifests").is_dir() or (d / "blobs").is_dir():
                    ollama_dirs.append(d)
    for odir in ollama_dirs:
        scanned_roots.append(str(odir))
        m, orph = _scan_ollama_store(odir)
        models.extend(m)
        prunable.extend(orph)

    # 3. LM Studio, llama.cpp, and local model directories
    local_specs: list[tuple[str, Path]] = [
        ("lmstudio", user_home / ".cache" / "lm-studio" / "models"),
        ("lmstudio", user_home / ".lmstudio" / "models"),
        ("llamacpp", user_home / ".cache" / "llama.cpp"),
        ("local", user_home / "models"),
    ]
    if include_system_paths:
        local_specs.extend(
            [
                ("local", Path("/var/lib/smoothllm/models")),
                ("local", Path("/srv/models")),
                ("local", Path("/models")),
            ]
        )
    if extra_dirs:
        for d in extra_dirs:
            local_specs.append(("local", d))

    seen_local: set[Path] = set()
    for src_name, ldir in local_specs:
        if not ldir.is_dir():
            continue
        resolved = ldir.resolve()
        if resolved in seen_local:
            continue
        seen_local.add(resolved)
        scanned_roots.append(str(ldir))
        m, inc = _scan_local_model_dir(ldir, source=src_name)
        models.extend(m)
        prunable.extend(inc)

    if source_filter:
        sf = source_filter.lower()
        models = [m for m in models if m["source"] == sf]
        prunable = [p for p in prunable if p["source"] == sf]

    models.sort(key=lambda item: (-item["size_bytes"], item["name"]))
    total_bytes = sum(m["size_bytes"] for m in models)
    prunable_bytes = sum(p["size_bytes"] for p in prunable)

    return {
        "scanned_roots": sorted(set(scanned_roots)),
        "model_count": len(models),
        "total_bytes": total_bytes,
        "total_human": format_bytes(total_bytes),
        "models": models,
        "prunable_count": len(prunable),
        "prunable_bytes": prunable_bytes,
        "prunable_human": format_bytes(prunable_bytes),
        "prunable": prunable,
    }


def _engine_artifact_specs(home: Path, tmp_dir: Path, include_system_paths: bool) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = [
        # vLLM
        {
            "engine": "vllm",
            "category": "compiler-cache",
            "path": home / ".cache" / "vllm",
            "description": "vLLM torch.compile / inductor / usage cache",
        },
        # SGLang / FlashInfer
        {
            "engine": "sglang",
            "category": "compiler-cache",
            "path": home / ".cache" / "sglang",
            "description": "SGLang runtime and kernel cache",
        },
        {
            "engine": "sglang",
            "category": "compiler-cache",
            "path": home / ".cache" / "flashinfer",
            "description": "FlashInfer JIT compiled kernel cache",
        },
        # llama.cpp
        {
            "engine": "llamacpp",
            "category": "runtime-cache",
            "path": home / ".cache" / "llama.cpp",
            "description": "llama.cpp cached downloads and runtime files",
        },
        # Ollama logs
        {
            "engine": "ollama",
            "category": "logs",
            "path": home / ".ollama" / "logs",
            "description": "Ollama server logs",
        },
        # LM Studio caches/logs
        {
            "engine": "lmstudio",
            "category": "logs",
            "path": home / ".lmstudio" / "server-logs",
            "description": "LM Studio server logs",
        },
        # PyTorch & Triton
        {
            "engine": "pytorch",
            "category": "compiler-cache",
            "path": home / ".cache" / "torch",
            "description": "PyTorch extensions, inductor, and hub cache",
        },
        {
            "engine": "triton",
            "category": "compiler-cache",
            "path": home / ".triton" / "cache",
            "description": "Triton compiled GPU kernel cache",
        },
        {
            "engine": "triton",
            "category": "compiler-cache",
            "path": home / ".cache" / "triton",
            "description": "Triton XDG compiled GPU kernel cache",
        },
        # ROCm / MIOpen
        {
            "engine": "rocm",
            "category": "compiler-cache",
            "path": home / ".cache" / "miopen",
            "description": "ROCm MIOpen compiled kernel database cache",
        },
        {
            "engine": "rocm",
            "category": "compiler-cache",
            "path": home / ".config" / "miopen",
            "description": "ROCm MIOpen user kernel DB",
        },
        # CUDA
        {
            "engine": "cuda",
            "category": "compiler-cache",
            "path": home / ".nv" / "ComputeCache",
            "description": "NVIDIA CUDA PTX/JIT ComputeCache",
        },
        {
            "engine": "cuda",
            "category": "shader-cache",
            "path": home / ".cache" / "nvidia",
            "description": "NVIDIA shader/driver cache",
        },
        # Mesa / Vulkan
        {
            "engine": "mesa",
            "category": "shader-cache",
            "path": home / ".cache" / "mesa_shader_cache",
            "description": "Mesa Vulkan/OpenGL shader cache",
        },
        {
            "engine": "mesa",
            "category": "shader-cache",
            "path": home / ".cache" / "mesa_shader_cache_db",
            "description": "Mesa fossilize shader cache DB",
        },
        # Hugging Face hub locks & xet cache
        {
            "engine": "huggingface",
            "category": "runtime-cache",
            "path": home / ".cache" / "huggingface" / "xet",
            "description": "Hugging Face Xet chunk cache",
        },
        {
            "engine": "huggingface",
            "category": "temp",
            "path": home / ".cache" / "huggingface" / "hub" / ".locks",
            "description": "Hugging Face Hub download lockfiles",
        },
        # pip / uv wheel caches (huge after installing PyTorch/ROCm/vLLM)
        {
            "engine": "pip-uv",
            "category": "package-cache",
            "path": home / ".cache" / "pip",
            "description": "pip downloaded wheel cache (PyTorch/ROCm/vLLM wheels)",
        },
        {
            "engine": "pip-uv",
            "category": "package-cache",
            "path": home / ".cache" / "uv",
            "description": "uv Python package/wheel cache",
        },
    ]

    if include_system_paths:
        specs.append(
            {
                "engine": "ollama",
                "category": "logs",
                "path": Path("/var/log/ollama"),
                "description": "System Ollama server logs",
            }
        )

    # Dynamic /tmp leftovers from PyTorch inductor, Triton, and ROCm comgr/rocBLAS.
    tmp_globs: list[tuple[str, str, str, str]] = [
        ("pytorch", "temp", "torchinductor_*", "PyTorch Inductor temporary compile directory"),
        ("triton", "temp", "triton_*", "Triton temporary compile directory"),
        ("rocm", "temp", "comgr-*", "ROCm LLVM comgr temporary compile directory"),
        ("rocm", "temp", "rocblas-*", "ROCm rocBLAS temporary kernel directory"),
    ]
    if tmp_dir.is_dir():
        for engine, category, pattern, desc in tmp_globs:
            for match in sorted(tmp_dir.glob(pattern)):
                specs.append(
                    {
                        "engine": engine,
                        "category": category,
                        "path": match,
                        "description": desc,
                    }
                )

    return specs


def discover_engine_artifacts(
    *,
    engines: list[str] | None = None,
    categories: list[str] | None = None,
    home: Path | None = None,
    tmp_dir: Path = Path("/tmp"),
    proc_root: Path = Path("/proc"),
    include_system_paths: bool = True,
) -> dict[str, Any]:
    """Discover inference-engine caches, GPU compiler caches, logs, and temp leftovers."""
    user_home = _resolve_home(home)
    running = _detect_running_engines(proc_root=proc_root)
    engine_set = {e.lower() for e in engines} if engines and "all" not in {e.lower() for e in engines} else None
    cat_set = {c.lower() for c in categories} if categories else None

    artifacts: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for spec in _engine_artifact_specs(user_home, tmp_dir, include_system_paths):
        path: Path = spec["path"]
        if not path.exists():
            continue
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        eng = spec["engine"]
        cat = spec["category"]
        if engine_set is not None and eng not in engine_set:
            continue
        if cat_set is not None and cat not in cat_set:
            continue
        size = _path_size_bytes(path)
        active_procs = running.get(eng, [])
        artifacts.append(
            {
                "id": _short_id(eng, str(resolved)),
                "engine": eng,
                "category": cat,
                "path": str(path),
                "size_bytes": size,
                "size_human": format_bytes(size),
                "description": spec["description"],
                "running_processes": active_procs,
                "safe_to_clean": len(active_procs) == 0,
            }
        )

    artifacts.sort(key=lambda item: (-item["size_bytes"], item["engine"], item["path"]))
    total_bytes = sum(a["size_bytes"] for a in artifacts)
    by_engine: dict[str, int] = {}
    for a in artifacts:
        by_engine[a["engine"]] = by_engine.get(a["engine"], 0) + a["size_bytes"]

    return {
        "artifact_count": len(artifacts),
        "total_bytes": total_bytes,
        "total_human": format_bytes(total_bytes),
        "by_engine": {k: {"bytes": v, "human": format_bytes(v)} for k, v in sorted(by_engine.items())},
        "running_engines": sorted(running.keys()),
        "artifacts": artifacts,
    }


def scan_storage_summary(
    *,
    extra_dirs: list[Path] | None = None,
    home: Path | None = None,
    tmp_dir: Path = Path("/tmp"),
    proc_root: Path = Path("/proc"),
    include_system_paths: bool = True,
) -> dict[str, Any]:
    """Return a combined summary of all discovered models and engine artifacts."""
    models_report = discover_models(
        extra_dirs=extra_dirs,
        home=home,
        include_system_paths=include_system_paths,
    )
    engines_report = discover_engine_artifacts(
        home=home,
        tmp_dir=tmp_dir,
        proc_root=proc_root,
        include_system_paths=include_system_paths,
    )
    reclaimable_now = models_report["prunable_bytes"] + engines_report["total_bytes"]
    return {
        "models": models_report,
        "engines": engines_report,
        "summary": {
            "model_count": models_report["model_count"],
            "models_bytes": models_report["total_bytes"],
            "models_human": models_report["total_human"],
            "prunable_model_junk_bytes": models_report["prunable_bytes"],
            "prunable_model_junk_human": models_report["prunable_human"],
            "engine_artifact_count": engines_report["artifact_count"],
            "engine_artifacts_bytes": engines_report["total_bytes"],
            "engine_artifacts_human": engines_report["total_human"],
            "quick_reclaimable_bytes": reclaimable_now,
            "quick_reclaimable_human": format_bytes(reclaimable_now),
        },
    }


def _safe_delete_path(path: Path) -> int:
    """Delete a file or directory safely (never following symlinks). Returns bytes freed."""
    if not path.exists() and not path.is_symlink():
        return 0
    size = _path_size_bytes(path)
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)
    return size


def _ollama_unreferenced_blobs_after_removal(model: dict[str, Any], all_models: list[dict[str, Any]]) -> list[Path]:
    """Compute which Ollama blobs can be deleted safely when removing `model`."""
    store_dir = Path(model["store_dir"])
    blobs_dir = store_dir / "blobs"
    still_used: set[str] = set()
    for other in all_models:
        if other["id"] == model["id"] or other.get("source") != "ollama":
            continue
        if other.get("store_dir") != model["store_dir"]:
            continue
        still_used.update(other.get("blob_names", []))

    removable: list[Path] = []
    for bname in model.get("blob_names", []):
        if bname not in still_used:
            bpath = blobs_dir / bname
            if bpath.is_file():
                removable.append(bpath)
    return removable


def remove_model(
    query: str,
    *,
    extra_dirs: list[Path] | None = None,
    source_filter: str | None = None,
    home: Path | None = None,
    include_system_paths: bool = True,
    apply: bool = False,
    all_matches: bool = False,
) -> dict[str, Any]:
    """Remove a discovered model by ID, exact name, or substring (dry-run by default)."""
    report = discover_models(
        extra_dirs=extra_dirs,
        source_filter=source_filter,
        home=home,
        include_system_paths=include_system_paths,
    )
    all_models = report["models"]
    q_lower = query.lower()

    exact = [m for m in all_models if m["id"] == query or m["name"].lower() == q_lower or m["path"] == query]
    matches = exact if exact else [m for m in all_models if q_lower in m["name"].lower() or q_lower in m["id"].lower()]

    if not matches:
        return {
            "status": "not_found",
            "query": query,
            "apply": apply,
            "removed": [],
            "freed_bytes": 0,
            "freed_human": format_bytes(0),
            "error": f"No model matched '{query}'. Run `smoothllm-clean models list` to see available models.",
        }

    if len(matches) > 1 and not all_matches:
        return {
            "status": "ambiguous",
            "query": query,
            "apply": apply,
            "candidates": [{"id": m["id"], "name": m["name"], "source": m["source"], "size_human": m["size_human"]} for m in matches],
            "removed": [],
            "freed_bytes": 0,
            "freed_human": format_bytes(0),
            "error": f"Query '{query}' matched {len(matches)} models. Use an exact model ID or pass --all-matches.",
        }

    # For Ollama, compute blobs that become unreferenced once ALL selected matches are removed.
    match_ids = {m["id"] for m in matches}
    remaining_models = [m for m in all_models if m["id"] not in match_ids]

    planned: list[dict[str, Any]] = []
    total_bytes = 0
    for model in matches:
        paths_to_delete = [Path(p) for p in model["paths"]]
        shared_blobs_kept: list[str] = []
        if model["source"] == "ollama":
            # Re-evaluate against remaining_models so blobs shared only among matches are freed,
            # while blobs still used by remaining models are preserved.
            removable_blobs = _ollama_unreferenced_blobs_after_removal(model, remaining_models + [model])
            removable_names = {p.name for p in removable_blobs}
            shared_blobs_kept = [b for b in model.get("blob_names", []) if b not in removable_names]
            paths_to_delete.extend(removable_blobs)

        # Deduplicate paths across matches (e.g. if two matched Ollama tags shared a blob)
        item_bytes = 0
        deleted_paths: list[str] = []
        for p in paths_to_delete:
            if not p.exists() and not p.is_symlink():
                continue
            if apply:
                item_bytes += _safe_delete_path(p)
            else:
                item_bytes += _path_size_bytes(p)
            deleted_paths.append(str(p))

        total_bytes += item_bytes
        planned.append(
            {
                "id": model["id"],
                "name": model["name"],
                "source": model["source"],
                "paths": deleted_paths,
                "shared_blobs_preserved": shared_blobs_kept,
                "bytes": item_bytes,
                "human": format_bytes(item_bytes),
            }
        )

    return {
        "status": "removed" if apply else "dry_run",
        "query": query,
        "apply": apply,
        "removed": planned,
        "freed_bytes": total_bytes,
        "freed_human": format_bytes(total_bytes),
    }


def prune_model_junk(
    *,
    extra_dirs: list[Path] | None = None,
    source_filter: str | None = None,
    home: Path | None = None,
    include_system_paths: bool = True,
    apply: bool = False,
) -> dict[str, Any]:
    """Remove incomplete downloads and orphaned Ollama blobs (dry-run by default)."""
    report = discover_models(
        extra_dirs=extra_dirs,
        source_filter=source_filter,
        home=home,
        include_system_paths=include_system_paths,
    )
    items = report["prunable"]
    total_bytes = 0
    cleaned: list[dict[str, Any]] = []
    for item in items:
        p = Path(item["path"])
        if not p.exists() and not p.is_symlink():
            continue
        size = _safe_delete_path(p) if apply else _path_size_bytes(p)
        total_bytes += size
        cleaned.append({**item, "bytes": size, "human": format_bytes(size)})

    return {
        "status": "pruned" if apply else "dry_run",
        "apply": apply,
        "count": len(cleaned),
        "items": cleaned,
        "freed_bytes": total_bytes,
        "freed_human": format_bytes(total_bytes),
    }


def clean_engine_artifacts(
    *,
    engines: list[str] | None = None,
    categories: list[str] | None = None,
    home: Path | None = None,
    tmp_dir: Path = Path("/tmp"),
    proc_root: Path = Path("/proc"),
    include_system_paths: bool = True,
    apply: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Clean inference engine caches, GPU compiler caches, logs, and temp dirs."""
    report = discover_engine_artifacts(
        engines=engines,
        categories=categories,
        home=home,
        tmp_dir=tmp_dir,
        proc_root=proc_root,
        include_system_paths=include_system_paths,
    )
    cleaned: list[dict[str, Any]] = []
    skipped_running: list[dict[str, Any]] = []
    freed_bytes = 0

    for artifact in report["artifacts"]:
        if not artifact["safe_to_clean"] and not force:
            skipped_running.append(artifact)
            continue
        p = Path(artifact["path"])
        if not p.exists() and not p.is_symlink():
            continue
        size = _safe_delete_path(p) if apply else _path_size_bytes(p)
        freed_bytes += size
        cleaned.append({**artifact, "bytes": size, "human": format_bytes(size)})

    return {
        "status": "cleaned" if apply else "dry_run",
        "apply": apply,
        "force": force,
        "cleaned_count": len(cleaned),
        "cleaned": cleaned,
        "skipped_running_count": len(skipped_running),
        "skipped_running": skipped_running,
        "freed_bytes": freed_bytes,
        "freed_human": format_bytes(freed_bytes),
    }
