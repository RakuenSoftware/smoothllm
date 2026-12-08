import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from smoothllm.clean_cli import main as clean_main
from smoothllm.cleanup import (
    clean_engine_artifacts,
    discover_engine_artifacts,
    discover_models,
    prune_model_junk,
    remove_model,
    scan_storage_summary,
)


class TestCleanup(unittest.TestCase):
    def _create_hf_model(self, home: Path, org: str, repo: str, size: int = 1024, incomplete: bool = False) -> Path:
        hub = home / ".cache" / "huggingface" / "hub"
        mdir = hub / f"models--{org}--{repo}"
        blobs = mdir / "blobs"
        blobs.mkdir(parents=True, exist_ok=True)
        (blobs / "abc123").write_bytes(b"x" * size)
        if incomplete:
            (blobs / "partial999.incomplete").write_bytes(b"z" * 256)
        locks = hub / ".locks" / f"models--{org}--{repo}"
        locks.mkdir(parents=True, exist_ok=True)
        (locks / "abc123.lock").write_bytes(b"")
        return mdir

    def _create_ollama_store(self, home: Path) -> Path:
        store = home / ".ollama" / "models"
        blobs = store / "blobs"
        blobs.mkdir(parents=True, exist_ok=True)

        # Shared blob + unique blobs + orphan + partial
        (blobs / "sha256-shared").write_bytes(b"s" * 2048)
        (blobs / "sha256-only-a").write_bytes(b"a" * 1024)
        (blobs / "sha256-only-b").write_bytes(b"b" * 512)
        (blobs / "sha256-orphan").write_bytes(b"o" * 768)
        (blobs / "sha256-dl-partial-0").write_bytes(b"p" * 128)

        ma = store / "manifests" / "registry.ollama.ai" / "library" / "qwen3" / "8b"
        ma.parent.mkdir(parents=True, exist_ok=True)
        ma.write_text(
            json.dumps(
                {
                    "config": {"digest": "sha256:shared"},
                    "layers": [{"digest": "sha256:only-a"}],
                }
            ),
            encoding="utf-8",
        )

        mb = store / "manifests" / "registry.ollama.ai" / "library" / "qwen3" / "14b"
        mb.parent.mkdir(parents=True, exist_ok=True)
        mb.write_text(
            json.dumps(
                {
                    "config": {"digest": "sha256:shared"},
                    "layers": [{"digest": "sha256:only-b"}],
                }
            ),
            encoding="utf-8",
        )
        return store

    def test_hf_and_local_sharded_gguf_and_safetensors_discovery_and_removal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            hf_dir = self._create_hf_model(home, "Qwen", "Qwen3-8B", size=4096, incomplete=True)

            # Multi-part GGUF shards + standalone GGUF + safetensors directory
            models_dir = home / "models"
            models_dir.mkdir()
            (models_dir / "llama-Q4_K_M-00001-of-00002.gguf").write_bytes(b"1" * 1000)
            (models_dir / "llama-Q4_K_M-00002-of-00002.gguf").write_bytes(b"2" * 1000)
            (models_dir / "tiny.gguf").write_bytes(b"t" * 500)
            st_dir = models_dir / "my-safetensors-model"
            st_dir.mkdir()
            (st_dir / "config.json").write_text("{}", encoding="utf-8")
            (st_dir / "model.safetensors").write_bytes(b"w" * 2000)

            report = discover_models(home=home, include_system_paths=False)
            self.assertEqual(report["model_count"], 4)
            names = {m["name"] for m in report["models"]}
            self.assertIn("Qwen/Qwen3-8B", names)
            self.assertIn("tiny.gguf", names)
            self.assertIn("my-safetensors-model", names)
            self.assertTrue(any("2 shards" in n for n in names))
            # HF incomplete download flagged in prunable
            self.assertEqual(report["prunable_count"], 1)

            # Dry-run removal leaves files untouched
            dry = remove_model("Qwen/Qwen3-8B", home=home, include_system_paths=False, apply=False)
            self.assertEqual(dry["status"], "dry_run")
            self.assertTrue(hf_dir.exists())

            # Apply removes both HF model dir and its .locks dir
            applied = remove_model("Qwen/Qwen3-8B", home=home, include_system_paths=False, apply=True)
            self.assertEqual(applied["status"], "removed")
            self.assertFalse(hf_dir.exists())
            self.assertFalse((home / ".cache/huggingface/hub/.locks/models--Qwen--Qwen3-8B").exists())

            # Removing sharded GGUF deletes all shards at once
            sharded_res = remove_model("llama-Q4_K_M", home=home, include_system_paths=False, apply=True)
            self.assertEqual(sharded_res["status"], "removed")
            self.assertEqual(len(sharded_res["removed"][0]["paths"]), 2)
            self.assertFalse((models_dir / "llama-Q4_K_M-00001-of-00002.gguf").exists())
            self.assertFalse((models_dir / "llama-Q4_K_M-00002-of-00002.gguf").exists())

    def test_ollama_shared_blob_protection_and_orphan_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            store = self._create_ollama_store(home)
            blobs = store / "blobs"

            report = discover_models(home=home, include_system_paths=False)
            self.assertEqual(report["model_count"], 2)
            # orphan + partial blob detected
            self.assertEqual(report["prunable_count"], 2)

            # Removing qwen3:8b must delete sha256-only-a, but PRESERVE sha256-shared (still used by qwen3:14b)
            res = remove_model("qwen3:8b", home=home, include_system_paths=False, apply=True)
            self.assertEqual(res["status"], "removed")
            self.assertFalse((blobs / "sha256-only-a").exists())
            self.assertTrue((blobs / "sha256-shared").exists())
            self.assertTrue((blobs / "sha256-only-b").exists())
            self.assertIn("sha256-shared", res["removed"][0]["shared_blobs_preserved"])

            # Pruning removes orphan + partial while keeping referenced blobs
            pruned = prune_model_junk(home=home, include_system_paths=False, apply=True)
            self.assertEqual(pruned["status"], "pruned")
            self.assertEqual(pruned["count"], 2)
            self.assertFalse((blobs / "sha256-orphan").exists())
            self.assertFalse((blobs / "sha256-dl-partial-0").exists())
            self.assertTrue((blobs / "sha256-shared").exists())

    def test_engine_artifact_cleanup_respects_running_processes_and_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            tmp_dir = root / "tmp"
            proc_root = root / "proc"

            (home / ".cache" / "vllm").mkdir(parents=True)
            (home / ".cache" / "vllm" / "compile.bin").write_bytes(b"v" * 2048)
            (home / ".cache" / "miopen").mkdir(parents=True)
            (home / ".cache" / "miopen" / "kern.db").write_bytes(b"m" * 1024)
            (tmp_dir / "torchinductor_root").mkdir(parents=True)
            (tmp_dir / "torchinductor_root" / "a.so").write_bytes(b"i" * 512)

            # Fake a running vllm process in proc_root
            fake_pid = proc_root / "4242"
            fake_pid.mkdir(parents=True)
            (fake_pid / "cmdline").write_bytes(b"python3\x00-m\x00vllm.entrypoints.openai.api_server\x00")

            listed = discover_engine_artifacts(
                home=home,
                tmp_dir=tmp_dir,
                proc_root=proc_root,
                include_system_paths=False,
            )
            self.assertEqual(listed["artifact_count"], 3)
            self.assertIn("vllm", listed["running_engines"])

            # Without --force, vllm and rocm/pytorch (which match vllm) are skipped
            res_safe = clean_engine_artifacts(
                engines=["all"],
                home=home,
                tmp_dir=tmp_dir,
                proc_root=proc_root,
                include_system_paths=False,
                apply=True,
                force=False,
            )
            self.assertEqual(res_safe["cleaned_count"], 0)
            self.assertEqual(res_safe["skipped_running_count"], 3)
            self.assertTrue((home / ".cache" / "vllm").exists())

            # With --force, all 3 are cleaned
            res_force = clean_engine_artifacts(
                engines=["all"],
                home=home,
                tmp_dir=tmp_dir,
                proc_root=proc_root,
                include_system_paths=False,
                apply=True,
                force=True,
            )
            self.assertEqual(res_force["cleaned_count"], 3)
            self.assertFalse((home / ".cache" / "vllm").exists())
            self.assertFalse((home / ".cache" / "miopen").exists())
            self.assertFalse((tmp_dir / "torchinductor_root").exists())

    def test_scan_storage_summary_and_cli_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "demo.gguf").write_bytes(b"g" * 1024)
            summary = scan_storage_summary(
                extra_dirs=[root],
                home=root,
                tmp_dir=root / "empty_tmp",
                proc_root=root / "empty_proc",
                include_system_paths=False,
            )
            self.assertEqual(summary["summary"]["model_count"], 1)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = clean_main(["models", "list", "--dir", str(root), "--json"])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertTrue(any(m["name"] == "demo.gguf" for m in data["models"]))


if __name__ == "__main__":
    unittest.main()
