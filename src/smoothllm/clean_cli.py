"""CLI entry point for `smoothllm-clean`: model & inference-engine cleanup."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from smoothllm.cleanup import (
    clean_engine_artifacts,
    discover_engine_artifacts,
    discover_models,
    prune_model_junk,
    remove_model,
    scan_storage_summary,
)

_SOURCE_ALIASES = {
    "hf": "huggingface",
    "huggingface": "huggingface",
    "ollama": "ollama",
    "lmstudio": "lmstudio",
    "llamacpp": "llamacpp",
    "llama.cpp": "llamacpp",
    "local": "local",
}


def _normalize_source(value: str | None) -> str | None:
    if not value:
        return None
    return _SOURCE_ALIASES.get(value.lower(), value.lower())


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2))


def _cmd_scan(args: argparse.Namespace) -> int:
    extra = [Path(d) for d in (args.dir or [])]
    report = scan_storage_summary(extra_dirs=extra or None)
    if args.json:
        _print_json(report)
        return 0

    s = report["summary"]
    print("SmoothLLM Storage & Cleanup Overview")
    print("=" * 42)
    print(f"Models discovered:          {s['model_count']} ({s['models_human']})")
    print(f"Incomplete / orphan blobs:  {report['models']['prunable_count']} ({s['prunable_model_junk_human']})")
    print(f"Engine caches / leftovers:  {s['engine_artifact_count']} ({s['engine_artifacts_human']})")
    print(f"Quick-reclaimable (safe):   {s['quick_reclaimable_human']}")
    if report["engines"]["running_engines"]:
        print(f"Running engines detected:   {', '.join(report['engines']['running_engines'])}")
    if report["models"]["models"]:
        print("\nTop Models:")
        for m in report["models"]["models"][:10]:
            flag = " [incomplete]" if m.get("incomplete") else ""
            print(f"  {m['id']}  {m['size_human']:>10}  [{m['source']:<11}]  {m['name']}{flag}")
    if report["engines"]["by_engine"]:
        print("\nEngine Artifacts by Component:")
        for eng, info in sorted(
            report["engines"]["by_engine"].items(),
            key=lambda kv: -kv[1]["bytes"],
        ):
            print(f"  {eng:<14} {info['human']:>10}")
    print("\nNext steps:")
    print("  smoothllm-clean models list")
    print("  smoothllm-clean models prune --apply")
    print("  smoothllm-clean engines list")
    print("  smoothllm-clean engines clean --engine <name|all> --apply")
    return 0


def _cmd_models_list(args: argparse.Namespace) -> int:
    extra = [Path(d) for d in (args.dir or [])]
    report = discover_models(
        extra_dirs=extra or None,
        source_filter=_normalize_source(args.source),
    )
    if args.json:
        _print_json(report)
        return 0

    print(f"Discovered {report['model_count']} models ({report['total_human']}):")
    if not report["models"]:
        print("  (none found)")
    for m in report["models"]:
        flag = " [incomplete]" if m.get("incomplete") else ""
        print(f"  {m['id']}  {m['size_human']:>10}  [{m['source']:<11}]  {m['name']}{flag}")
        print(f"      path: {m['path']}")
    if report["prunable_count"]:
        print(f"\nPrunable incomplete downloads / orphaned blobs: {report['prunable_count']} ({report['prunable_human']})")
        print("  Run `smoothllm-clean models prune --apply` to reclaim.")
    return 0


def _cmd_models_rm(args: argparse.Namespace) -> int:
    extra = [Path(d) for d in (args.dir or [])]
    res = remove_model(
        args.query,
        extra_dirs=extra or None,
        source_filter=_normalize_source(args.source),
        apply=args.apply,
        all_matches=args.all_matches,
    )
    if args.json:
        _print_json(res)
        return 0 if res["status"] in ("removed", "dry_run") else 1

    if res["status"] == "not_found":
        print(f"ERROR: {res['error']}", file=sys.stderr)
        return 1
    if res["status"] == "ambiguous":
        print(f"ERROR: {res['error']}", file=sys.stderr)
        for cand in res["candidates"]:
            print(f"  {cand['id']}  {cand['size_human']:>10}  [{cand['source']}]  {cand['name']}", file=sys.stderr)
        return 1

    mode = "REMOVED" if args.apply else "DRY-RUN (pass --apply to delete)"
    print(f"[{mode}] Total reclaimable: {res['freed_human']}")
    for item in res["removed"]:
        print(f"  - {item['id']} [{item['source']}] {item['name']} ({item['human']})")
        for p in item["paths"]:
            print(f"      {p}")
        if item.get("shared_blobs_preserved"):
            print(f"      preserved {len(item['shared_blobs_preserved'])} shared Ollama blob(s)")
    return 0


def _cmd_models_prune(args: argparse.Namespace) -> int:
    extra = [Path(d) for d in (args.dir or [])]
    res = prune_model_junk(
        extra_dirs=extra or None,
        source_filter=_normalize_source(args.source),
        apply=args.apply,
    )
    if args.json:
        _print_json(res)
        return 0

    mode = "PRUNED" if args.apply else "DRY-RUN (pass --apply to delete)"
    print(f"[{mode}] {res['count']} item(s), {res['freed_human']}:")
    for item in res["items"]:
        print(f"  - [{item['source']}/{item['kind']}] {item['human']:>10}  {item['path']}")
    return 0


def _cmd_engines_list(args: argparse.Namespace) -> int:
    report = discover_engine_artifacts(
        engines=args.engine or None,
        categories=args.category or None,
    )
    if args.json:
        _print_json(report)
        return 0

    print(f"Discovered {report['artifact_count']} engine artifact(s) ({report['total_human']}):")
    if not report["artifacts"]:
        print("  (none found)")
    for a in report["artifacts"]:
        status = "RUNNING" if not a["safe_to_clean"] else "idle"
        print(f"  [{a['engine']:<11}] {a['size_human']:>10}  ({a['category']}, {status})  {a['path']}")
        print(f"      {a['description']}")
    return 0


def _cmd_engines_clean(args: argparse.Namespace) -> int:
    if not args.engine and not args.all:
        print("ERROR: specify --engine <name> (repeatable) or --all.", file=sys.stderr)
        return 2
    engines = ["all"] if args.all else args.engine
    res = clean_engine_artifacts(
        engines=engines,
        categories=args.category or None,
        apply=args.apply,
        force=args.force,
    )
    if args.json:
        _print_json(res)
        return 0

    mode = "CLEANED" if args.apply else "DRY-RUN (pass --apply to delete)"
    print(f"[{mode}] {res['cleaned_count']} artifact(s), {res['freed_human']}:")
    for a in res["cleaned"]:
        print(f"  - [{a['engine']}/{a['category']}] {a['human']:>10}  {a['path']}")
    if res["skipped_running_count"]:
        print(f"\nSkipped {res['skipped_running_count']} artifact(s) belonging to running engine(s) (use --force to override):")
        for a in res["skipped_running"]:
            pids = ", ".join(str(p["pid"]) for p in a["running_processes"])
            print(f"  - [{a['engine']}] {a['path']} (active PIDs: {pids})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smoothllm-clean",
        description="Discover and safely clean LLM models and inference-engine caches/leftovers.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Show an overview of all models and engine caches")
    p_scan.add_argument("--dir", action="append", help="Additional model directory to scan (repeatable)")
    p_scan.add_argument("--json", action="store_true", help="Emit JSON output")
    p_scan.set_defaults(func=_cmd_scan)

    p_models = sub.add_parser("models", help="Inspect, remove, or prune LLM models")
    models_sub = p_models.add_subparsers(dest="models_command", required=True)

    p_mlist = models_sub.add_parser("list", help="List discovered models across all stores")
    p_mlist.add_argument("--source", help="Filter by source (hf, ollama, lmstudio, llamacpp, local)")
    p_mlist.add_argument("--dir", action="append", help="Additional model directory to scan (repeatable)")
    p_mlist.add_argument("--json", action="store_true", help="Emit JSON output")
    p_mlist.set_defaults(func=_cmd_models_list)

    p_mrm = models_sub.add_parser("rm", help="Remove a model cleanly (dry-run by default)")
    p_mrm.add_argument("query", help="Model ID (e.g. hf:abcd123456), exact name, or substring")
    p_mrm.add_argument("--source", help="Filter by source (hf, ollama, lmstudio, llamacpp, local)")
    p_mrm.add_argument("--dir", action="append", help="Additional model directory to scan (repeatable)")
    p_mrm.add_argument("--all-matches", action="store_true", help="Remove all models matching query")
    p_mrm.add_argument("--apply", action="store_true", help="Actually delete files (default is dry-run)")
    p_mrm.add_argument("--json", action="store_true", help="Emit JSON output")
    p_mrm.set_defaults(func=_cmd_models_rm)

    p_mprune = models_sub.add_parser("prune", help="Prune incomplete downloads and orphaned Ollama blobs")
    p_mprune.add_argument("--source", help="Filter by source (hf, ollama, lmstudio, llamacpp, local)")
    p_mprune.add_argument("--dir", action="append", help="Additional model directory to scan (repeatable)")
    p_mprune.add_argument("--apply", action="store_true", help="Actually delete files (default is dry-run)")
    p_mprune.add_argument("--json", action="store_true", help="Emit JSON output")
    p_mprune.set_defaults(func=_cmd_models_prune)

    p_engines = sub.add_parser("engines", help="Inspect or clean inference-engine caches and leftovers")
    eng_sub = p_engines.add_subparsers(dest="engines_command", required=True)

    p_elist = eng_sub.add_parser("list", help="List inference-engine caches, logs, and temp leftovers")
    p_elist.add_argument(
        "--engine",
        action="append",
        help="Filter by engine/component (vllm, ollama, llamacpp, sglang, lmstudio, pytorch, triton, rocm, cuda, mesa, huggingface, pip-uv)",
    )
    p_elist.add_argument("--category", action="append", help="Filter by category (compiler-cache, shader-cache, runtime-cache, package-cache, logs, temp)")
    p_elist.add_argument("--json", action="store_true", help="Emit JSON output")
    p_elist.set_defaults(func=_cmd_engines_list)

    p_eclean = eng_sub.add_parser("clean", help="Clean inference-engine caches and leftovers (dry-run by default)")
    p_eclean.add_argument("--engine", action="append", help="Engine/component to clean (repeatable)")
    p_eclean.add_argument("--category", action="append", help="Filter by category (repeatable)")
    p_eclean.add_argument("--all", action="store_true", help="Clean artifacts for all detected engines/components")
    p_eclean.add_argument("--apply", action="store_true", help="Actually delete files (default is dry-run)")
    p_eclean.add_argument("--force", action="store_true", help="Clean even if a matching engine process is running")
    p_eclean.add_argument("--json", action="store_true", help="Emit JSON output")
    p_eclean.set_defaults(func=_cmd_engines_clean)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
