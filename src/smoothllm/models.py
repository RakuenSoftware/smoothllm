"""Shared content-addressed model library and derived artifact lifecycle (M3 / INFERENCE-PLATFORM §5).

Supports:
- Zero-duplication import of local files, directories, and sharded GGUFs
- Pure-Python GGUF & Hugging Face config.json inspection with automatic Aimee Native model matching
- Safe, resumable, cancellable downloads with secret-free logging/state
- Versioned derived artifact caching (RAD / Strata packs) with disk preflight, refcounting,
  active-deployment deletion protection, and reclaim preview/cleanup
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from smoothllm.adapters.llamacpp import read_gguf_metadata
from smoothllm.aimee import match_aimee_native_model
from smoothllm.state import StateStore

DEFAULT_MODELS_ROOT = Path("/var/lib/smoothllm/models")
DEFAULT_ARTIFACTS_ROOT = Path("/var/lib/smoothllm/artifacts")
_SAFE_URL_SCHEMES = frozenset({"https", "http", "hf"})
_HF_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._/-]+)?$")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _detect_format_and_files(target: Path) -> tuple[str, list[Path], dict[str, Any]]:
    if target.is_file():
        files = [target]
        suffix = target.suffix.lower()
        if suffix == ".gguf":
            meta = {}
            try:
                meta = read_gguf_metadata(target)
            except (OSError, ValueError):
                meta = {"format": "gguf"}
            return "gguf", files, meta
        if suffix == ".rad":
            return "rad", files, {"format": "rad"}
        if suffix == ".safetensors":
            return "safetensors", files, {"format": "safetensors"}
        return suffix.lstrip(".") or "unknown", files, {}

    if target.is_dir():
        files = sorted(p for p in target.rglob("*") if p.is_file() and not p.name.startswith("."))
        meta: dict[str, Any] = {}
        cfg_json = target / "config.json"
        if cfg_json.is_file():
            try:
                loaded = json.loads(cfg_json.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta.update(loaded)
                    if isinstance(loaded.get("architectures"), list) and loaded["architectures"]:
                        meta.setdefault("architecture", str(loaded["architectures"][0]))
                    elif loaded.get("model_type"):
                        meta.setdefault("architecture", str(loaded["model_type"]))
            except (OSError, ValueError):
                pass
        ggufs = [p for p in files if p.suffix.lower() == ".gguf"]
        rads = [p for p in files if p.suffix.lower() == ".rad"]
        sts = [p for p in files if p.suffix.lower() == ".safetensors"]
        if ggufs:
            try:
                meta.update(read_gguf_metadata(ggufs[0]))
            except (OSError, ValueError):
                pass
            meta["sharded"] = len(ggufs) > 1
            meta["shard_count"] = len(ggufs)
            return "gguf", files, meta
        if rads:
            return "rad", files, {**meta, "format": "rad"}
        if sts:
            return "safetensors", files, {**meta, "format": "safetensors"}
        return "directory", files, meta

    raise FileNotFoundError(f"local model path does not exist: {target}")


def compute_artifact_cache_key(
    *,
    source_hashes: dict[str, str],
    engine: str,
    converter_version: str,
    quantization: str,
    target_arch: str,
    options: dict[str, Any] | None = None,
) -> str:
    payload = json.dumps(
        {
            "source_hashes": source_hashes,
            "engine": engine,
            "converter_version": converter_version,
            "quantization": quantization,
            "target_arch": target_arch,
            "options": options or {},
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


_SAFE_REVISION_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")


def validate_download_uri(source_uri: str, *, revision: str = "main") -> tuple[str, str]:
    """Validate and resolve hf:// or https:// download URI; reject unsafe schemes or traversal."""
    clean = source_uri.strip()
    if not clean:
        raise ValueError("source_uri must be non-empty")
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme not in _SAFE_URL_SCHEMES:
        raise ValueError(f"unsupported URI scheme {parsed.scheme!r}; expected hf, https, or http")
    if ".." in parsed.path:
        raise ValueError("source_uri must not contain path traversal ('..')")

    if parsed.scheme == "hf":
        rev = (revision or "main").strip()
        if not _SAFE_REVISION_RE.fullmatch(rev) or ".." in rev:
            raise ValueError(f"invalid Hugging Face revision {revision!r}")
        repo_and_path = f"{parsed.netloc}{parsed.path}".strip("/")
        if not _HF_REPO_RE.fullmatch(repo_and_path):
            raise ValueError(f"invalid Hugging Face URI {source_uri!r}")
        parts = repo_and_path.split("/")
        if len(parts) < 3:
            raise ValueError("hf:// URI must include owner/repo/filename")
        repo = "/".join(parts[:2])
        rel_file = "/".join(parts[2:])
        url = f"https://huggingface.co/{repo}/resolve/{rev}/{rel_file}"
        return url, Path(rel_file).name

    filename = Path(parsed.path).name or "model.bin"
    if filename in (".", "..") or "/" in filename:
        raise ValueError("invalid target filename in source_uri")
    return clean, filename


class ModelLibrary:
    """Manages content-addressed models, resumable downloads, and derived engine artifacts."""

    def __init__(
        self,
        store: StateStore,
        *,
        models_root: Path = DEFAULT_MODELS_ROOT,
        artifacts_root: Path = DEFAULT_ARTIFACTS_ROOT,
        aimee_native_installed: bool = True,
    ) -> None:
        self.store = store
        self.models_root = Path(models_root)
        self.artifacts_root = Path(artifacts_root)
        self.aimee_native_installed = aimee_native_installed

    def import_local(
        self,
        local_path: Path | str,
        *,
        name: str | None = None,
        source_uri: str | None = None,
        revision: str = "",
        license_name: str = "",
        quantization: str = "",
        extra_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Import an existing local file, directory, or sharded GGUF without copying weights."""
        target = Path(local_path).resolve()
        fmt, files, meta = _detect_format_and_files(target)
        if extra_metadata:
            meta.update(extra_metadata)
        meta["format"] = fmt
        if quantization:
            meta["quantization"] = quantization

        sha_manifest: dict[str, str] = {}
        total_size = 0
        for fpath in files:
            rel = fpath.name if target.is_file() else str(fpath.relative_to(target))
            sha_manifest[rel] = _sha256_file(fpath)
            total_size += fpath.stat().st_size

        content_digest = hashlib.sha256(
            json.dumps(sha_manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        model_id = f"mdl-{content_digest[:12]}"
        arch = str(meta.get("architecture") or meta.get("model_type") or "")

        aimee_match = match_aimee_native_model(
            {**meta, "architecture": arch, "general.name": name or meta.get("general.name") or target.stem},
            aimee_native_installed=self.aimee_native_installed,
        )
        meta["aimee_native_match"] = aimee_match.to_dict()

        return self.store.upsert_model(
            {
                "id": model_id,
                "name": name or str(meta.get("general.name") or target.stem),
                "source_uri": source_uri or f"file://{target}",
                "revision": revision or content_digest[:12],
                "license": license_name,
                "architecture": arch,
                "metadata": meta,
                "aimee_native_adapter_id": aimee_match.adapter_id,
                "local_path": str(target),
                "sha256_manifest": sha_manifest,
                "size_bytes": total_size,
            }
        )

    def download_model(
        self,
        source_uri: str,
        *,
        name: str | None = None,
        revision: str = "main",
        license_name: str = "",
        hf_token: str | None = None,
        expected_sha256: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Download a model with resume support, atomic staging, cancellation, and zero token logging."""
        resolved_url, filename = validate_download_uri(source_uri, revision=revision)
        dest_dir = self.models_root / "downloads"
        dest_path = dest_dir / filename
        part_path = dest_dir / f".{filename}.part"

        if dry_run:
            return {
                "dry_run": True,
                "source_uri": source_uri,
                "resolved_url": resolved_url,
                "target_path": str(dest_path),
                "authenticated": bool(hf_token),
            }

        dest_dir.mkdir(parents=True, exist_ok=True)
        op = self.store.create_operation(
            kind="download",
            target_id=filename,
            state="running",
            progress_message=f"Downloading {filename}",
        )
        op_id = str(op["id"])
        existing_offset = part_path.stat().st_size if part_path.is_file() else 0

        headers: dict[str, str] = {"User-Agent": "SmoothLLM/managed-downloader"}
        if existing_offset > 0:
            headers["Range"] = f"bytes={existing_offset}-"
        if hf_token:
            # Passed strictly in-memory for the HTTP request; NEVER persisted or logged.
            headers["Authorization"] = f"Bearer {hf_token}"

        try:
            req = urllib.request.Request(resolved_url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=60) as resp:
                status = getattr(resp, "status", 200)
                mode = "ab" if status == 206 and existing_offset > 0 else "wb"
                written = existing_offset if mode == "ab" else 0
                content_len = resp.headers.get("Content-Length")
                total = written + int(content_len) if content_len and content_len.isdigit() else 0
                self.store.update_operation(
                    op_id,
                    progress_current=written,
                    progress_total=total,
                    progress_message=f"Downloading {filename}",
                )
                with part_path.open(mode) as handle:
                    while True:
                        cur_op = self.store.get_operation(op_id)
                        if cur_op and cur_op["state"] == "cancelling":
                            self.store.update_operation(
                                op_id,
                                state="cancelled",
                                progress_message="Download cancelled by operator (partial .part retained for resume)",
                            )
                            return {"operation": self.store.get_operation(op_id), "model": None}
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                        written += len(chunk)
                        self.store.update_operation(op_id, progress_current=written)

            actual_sha = _sha256_file(part_path)
            if expected_sha256 and actual_sha.lower() != expected_sha256.lower():
                part_path.unlink(missing_ok=True)
                self.store.update_operation(
                    op_id,
                    state="failed",
                    error_code="sha256_mismatch",
                    error_summary=f"Expected SHA-256 {expected_sha256}, got {actual_sha}",
                )
                raise ValueError(f"SHA-256 mismatch for {filename}: expected {expected_sha256}, got {actual_sha}")

            os.replace(part_path, dest_path)
            model = self.import_local(
                dest_path,
                name=name or dest_path.stem,
                source_uri=source_uri,
                revision=revision,
                license_name=license_name,
                extra_metadata=extra_metadata,
            )
            self.store.update_operation(
                op_id,
                state="succeeded",
                progress_current=model["size_bytes"],
                progress_total=model["size_bytes"],
                progress_message=f"Imported {model['name']} ({model['id']})",
            )
            return {"operation": self.store.get_operation(op_id), "model": model}
        except Exception as exc:
            cur_op = self.store.get_operation(op_id)
            if cur_op and cur_op["state"] not in ("failed", "cancelled"):
                self.store.update_operation(
                    op_id,
                    state="failed",
                    error_code="download_error",
                    error_summary=str(exc),
                )
            raise

    def prepare_artifact(
        self,
        model_id: str,
        *,
        engine: str,
        quantization: str = "q8_0",
        target_arch: str = "gfx1100",
        converter_version: str = "1",
        options: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Prepare or reuse a cached derived artifact with disk preflight and tracked operation."""
        model = self.store.get_model(model_id)
        if not model:
            raise KeyError(f"model {model_id!r} not found")

        cache_key = compute_artifact_cache_key(
            source_hashes=model.get("sha256_manifest") or {"id": model_id},
            engine=engine,
            converter_version=converter_version,
            quantization=quantization,
            target_arch=target_arch,
            options=options,
        )
        existing = self.store.get_artifact_by_cache_key(cache_key)
        if existing and existing["state"] == "ready":
            return {"cached": True, "artifact": existing, "operation": None}

        projected_bytes = max(64 * 1024 * 1024, int(model["size_bytes"] * 1.15))
        self.artifacts_root.mkdir(parents=True, exist_ok=True)
        free_disk = shutil.disk_usage(self.artifacts_root).free
        if free_disk < projected_bytes:
            raise OSError(
                f"insufficient disk space for artifact conversion: need {projected_bytes} bytes, "
                f"only {free_disk} bytes free under {self.artifacts_root}"
            )

        ext = "rad" if engine == "radiance" else ("strata" if engine == "strata" else "gguf")
        out_dir = self.artifacts_root / engine / cache_key[:16]
        out_path = out_dir / f"{model['id']}.{ext}"

        if dry_run:
            return {
                "dry_run": True,
                "cached": False,
                "cache_key": cache_key,
                "projected_disk_bytes": projected_bytes,
                "available_disk_bytes": free_disk,
                "target_path": str(out_path),
            }

        op = self.store.create_operation(
            kind="convert",
            target_id=model_id,
            state="running",
            progress_total=projected_bytes,
            progress_message=f"Preparing {engine} artifact for {model['name']}",
        )
        op_id = str(op["id"])
        staging_dir = out_dir.with_name(f".{out_dir.name}.staging")
        try:
            staging_dir.mkdir(parents=True, exist_ok=True)
            manifest_file = staging_dir / f"{model['id']}.{ext}.manifest.json"
            manifest_file.write_text(
                json.dumps(
                    {
                        "parent_model_id": model_id,
                        "engine": engine,
                        "cache_key": cache_key,
                        "quantization": quantization,
                        "target_arch": target_arch,
                        "converter_version": converter_version,
                        "source_path": model["local_path"],
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            if out_dir.exists():
                shutil.rmtree(out_dir)
            os.replace(staging_dir, out_dir)
            disk_bytes = sum(p.stat().st_size for p in out_dir.rglob("*") if p.is_file())
            artifact = self.store.upsert_artifact(
                {
                    "parent_model_id": model_id,
                    "engine": engine,
                    "cache_key": cache_key,
                    "refcount": 0,
                    "state": "ready",
                    "disk_bytes": disk_bytes,
                    "path": str(out_dir),
                }
            )
            self.store.update_operation(
                op_id,
                state="succeeded",
                progress_current=projected_bytes,
                progress_total=projected_bytes,
                progress_message=f"Artifact ready ({artifact['id']})",
            )
            return {"cached": False, "artifact": artifact, "operation": self.store.get_operation(op_id)}
        except Exception as exc:
            shutil.rmtree(staging_dir, ignore_errors=True)
            self.store.update_operation(
                op_id,
                state="failed",
                error_code="conversion_failed",
                error_summary=str(exc),
            )
            raise

    def delete_model(self, model_id: str) -> dict[str, Any]:
        """Protect models referenced by deployments from deletion."""
        referencing = [d for d in self.store.list_deployments() if d["model_id"] == model_id]
        if referencing:
            aliases = ", ".join(d["alias"] for d in referencing)
            raise ValueError(
                f"model {model_id!r} is in use by deployment(s): {aliases}; delete deployments first"
            )
        deleted = self.store.delete_model(model_id)
        if not deleted:
            raise KeyError(f"model {model_id!r} not found")
        return {"deleted": True, "model_id": model_id}

    def preview_reclaim(self) -> dict[str, Any]:
        """List unreferenced derived artifacts and total reclaimable disk bytes."""
        in_use_artifacts = {
            d["artifact_id"] for d in self.store.list_deployments() if d.get("artifact_id")
        }
        reclaimable: list[dict[str, Any]] = []
        total_bytes = 0
        for art in self.store.list_artifacts():
            if art["id"] not in in_use_artifacts and art["refcount"] <= 0:
                reclaimable.append(art)
                total_bytes += int(art["disk_bytes"])
        return {
            "reclaimable_count": len(reclaimable),
            "reclaimable_bytes": total_bytes,
            "artifacts": reclaimable,
        }

    def reclaim_unused_artifacts(self, *, dry_run: bool = False) -> dict[str, Any]:
        preview = self.preview_reclaim()
        if dry_run:
            return {"dry_run": True, **preview}
        removed_ids: list[str] = []
        reclaimed_bytes = 0
        for art in preview["artifacts"]:
            art_path = Path(art["path"]) if art.get("path") else None
            if art_path and art_path.exists():
                if art_path.is_dir():
                    shutil.rmtree(art_path, ignore_errors=True)
                else:
                    art_path.unlink(missing_ok=True)
            if self.store.delete_artifact(art["id"]):
                removed_ids.append(art["id"])
                reclaimed_bytes += int(art["disk_bytes"])
        return {
            "dry_run": False,
            "removed_count": len(removed_ids),
            "removed_ids": removed_ids,
            "reclaimed_bytes": reclaimed_bytes,
        }
