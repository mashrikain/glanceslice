"""Command-line interface for GlanceSlice v3."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .compactor import GlanceSliceCompactor
from .doctor import run_doctor
from .exporter import export_static_demo
from .hooks import (
    format_restore_stdout,
    generate_install_configs,
    handle_precompact_event,
    handle_pretooluse_read_guard,
)
from .mcp_server import GlanceSliceMCPServer, _default_store_root
from .schema import CompactionRequest
from .studio import serve_studio


def _read_stdin_json_optional() -> dict:
    try:
        if not sys.stdin.isatty():
            raw = sys.stdin.read().strip()
            if raw:
                return json.loads(raw)
    except Exception:
        pass
    return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="glanceslice", description="GlanceSlice v3 3-plane visual context compactor")
    parser.add_argument("--store", default=str(_default_store_root()), help="Snapshot & lossless blob store directory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_compact = sub.add_parser("compact", help="Compact a workspace using a JSON request file or CLI flags")
    p_compact.add_argument("--request-json", help="Path to CompactionRequest JSON file")
    p_compact.add_argument("--workspace", help="Workspace root directory")
    p_compact.add_argument("--objective", default="Understand and edit codebase")
    p_compact.add_argument("--provider", default="auto")
    p_compact.add_argument("--parent", default=None)
    p_compact.add_argument("--include-all", action="store_true")

    p_auto = sub.add_parser("auto", help="Zero-config git-aware compaction")
    p_auto.add_argument("workspace")
    p_auto.add_argument("--objective", default="Understand, debug, and edit active repository files")
    p_auto.add_argument("--provider", default="auto")
    p_auto.add_argument("--parent", default=None)
    p_auto.add_argument("--max-pages", type=int, default=3)

    p_tr = sub.add_parser("transcript", help="Compact a real Claude Code / Codex JSONL or Markdown transcript")
    p_tr.add_argument("workspace")
    p_tr.add_argument("transcript_path")
    p_tr.add_argument("--objective", default="")
    p_tr.add_argument("--provider", default="auto")
    p_tr.add_argument("--parent", default=None)
    p_tr.add_argument("--max-pages", type=int, default=3)

    p_expand = sub.add_parser("expand", help="Expand a short anchor ID, symbol, or path:start-end verbatim")
    p_expand.add_argument("snapshot_id")
    p_expand.add_argument("query")
    p_expand.add_argument("--no-live-check", action="store_true")

    p_search = sub.add_parser("search", help="Search all Plane C symbols, files, history, and blobs")
    p_search.add_argument("snapshot_id")
    p_search.add_argument("query")
    p_search.add_argument("--kind", default=None)
    p_search.add_argument("--path-filter", default=None)
    p_search.add_argument("--limit", type=int, default=15)

    p_brief = sub.add_parser("recompact-brief", help="Show single-call recompaction brief for Compaction #2+")
    p_brief.add_argument("parent_snapshot_id")

    p_gc = sub.add_parser("gc", help="Prune old snapshots and unreferenced blobs")
    p_gc.add_argument("--keep-latest", type=int, default=10)
    p_gc.add_argument("--max-store-mb", type=float, default=250.0)

    sub.add_parser("doctor", help="Verify environment, fonts, zero-tofu coverage, and store health")

    p_studio = sub.add_parser("studio", help="Launch interactive GlanceSlice Studio blueprint viewer")
    p_studio.add_argument("--port", type=int, default=8765)

    p_exp = sub.add_parser("export-demo", help="Export zero-backend static GitHub Pages demo bundle")
    p_exp.add_argument("output_dir")
    p_exp.add_argument("--snapshots", nargs="*", default=None)

    sub.add_parser("status", help="List saved snapshots")
    sub.add_parser("mcp", help="Run MCP stdio JSON-RPC 2.0 server")

    p_cfg = sub.add_parser("install-config", help="Print Claude Code, Codex CLI, Cursor & Antigravity MCP/hook configs")
    p_cfg.add_argument("--code-dir", default=str(Path(__file__).resolve().parents[1]))

    sub.add_parser("hook-precompact", help="PreCompact hook (reads JSON on stdin)")
    p_pt = sub.add_parser("hook-pretooluse", help="PreToolUse Read guard (reads JSON on stdin)")
    p_pt.add_argument("--max-lines", type=int, default=600)
    sub.add_parser("hook-restore", help="SessionStart(compact) hook helper")

    args = parser.parse_args(argv)
    store_root = Path(args.store).resolve()

    if args.cmd == "mcp":
        GlanceSliceMCPServer(store_root).serve_stdio()
        return 0
    if args.cmd == "studio":
        serve_studio(store_root, port=args.port)
        return 0
    if args.cmd == "export-demo":
        print(json.dumps(export_static_demo(store_root, args.output_dir, snapshot_ids=args.snapshots), indent=2))
        return 0
    if args.cmd == "doctor":
        rep = run_doctor(store_root)
        print(json.dumps(rep, indent=2))
        return 0 if rep.get("ok") else 1
    if args.cmd == "install-config":
        print(json.dumps(generate_install_configs(args.code_dir, store_root), indent=2))
        return 0
    if args.cmd == "hook-precompact":
        print(handle_precompact_event(store_root, _read_stdin_json_optional()))
        return 0
    if args.cmd == "hook-pretooluse":
        ev = _read_stdin_json_optional()
        print(json.dumps(handle_pretooluse_read_guard(ev, max_lines=args.max_lines)))
        return 0
    if args.cmd == "hook-restore":
        print(format_restore_stdout(store_root))
        return 0

    compactor = GlanceSliceCompactor(store_root)

    if args.cmd == "gc":
        print(json.dumps(compactor.store.gc(keep_latest=args.keep_latest, max_store_mb=args.max_store_mb), indent=2))
        return 0

    if args.cmd == "auto":
        m = compactor.auto_compact(
            args.workspace,
            args.objective,
            provider_profile=args.provider,
            parent_snapshot_id=args.parent,
            max_sheet_pages=args.max_pages,
        )
        print(json.dumps({"snapshot_id": m["snapshot_id"], "generation": m["generation"], "master_map": m["master_map"]["path"], "sheets": [s["path"] for s in m["sheets"]], "security": m["control_plane"]["security"], "token_accounting": m["token_accounting"]}, indent=2))
        return 0

    if args.cmd == "transcript":
        m = compactor.compact_transcript(
            args.workspace,
            args.transcript_path,
            objective=args.objective,
            provider_profile=args.provider,
            parent_snapshot_id=args.parent,
            max_sheet_pages=args.max_pages,
        )
        print(json.dumps({"snapshot_id": m["snapshot_id"], "generation": m["generation"], "transcript_stats": m.get("transcript_stats"), "master_map": m["master_map"]["path"], "sheets": [s["path"] for s in m["sheets"]], "token_accounting": m["token_accounting"]}, indent=2))
        return 0

    if args.cmd == "compact":
        if args.request_json:
            req = CompactionRequest.from_dict(json.loads(Path(args.request_json).read_text(encoding="utf-8")))
        else:
            if not args.workspace:
                parser.error("--workspace or --request-json is required")
            req = CompactionRequest.from_dict(
                {
                    "workspace_root": args.workspace,
                    "objective": args.objective,
                    "provider_profile": args.provider,
                    "parent_snapshot_id": args.parent,
                    "include_unlisted_workspace_files": bool(args.include_all),
                }
            )
        m = compactor.compact(req)
        print(json.dumps({"snapshot_id": m["snapshot_id"], "generation": m["generation"], "master_map": m["master_map"]["path"], "sheets": [s["path"] for s in m["sheets"]], "token_accounting": m["token_accounting"]}, indent=2))
        return 0

    if args.cmd == "expand":
        print(json.dumps(compactor.store.expand(args.snapshot_id, args.query, check_live_disk=not args.no_live_check), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "search":
        print(json.dumps(compactor.store.search(args.snapshot_id, args.query, kind=args.kind, path_filter=args.path_filter, limit=args.limit), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "recompact-brief":
        print(json.dumps(compactor.prepare_recompaction_brief(args.parent_snapshot_id), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "status":
        print(json.dumps({"store_root": str(store_root), "snapshots": compactor.store.list_snapshots()}, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
