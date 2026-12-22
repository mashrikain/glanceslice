"""Command-line interface for GlanceSlice v2."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .compactor import GlanceSliceCompactor
from .hooks import format_precompact_stdout, format_restore_stdout, generate_install_configs
from .mcp_server import GlanceSliceMCPServer, _default_store_root
from .schema import CompactionRequest
from .studio import serve_studio


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="glanceslice", description="GlanceSlice v2 3-plane visual context compactor")
    parser.add_argument("--store", default=str(_default_store_root()), help="Snapshot & lossless blob store directory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_compact = sub.add_parser("compact", help="Compact a workspace using a JSON request file or CLI flags")
    p_compact.add_argument("--request-json", help="Path to CompactionRequest JSON file")
    p_compact.add_argument("--workspace", help="Workspace root directory")
    p_compact.add_argument("--objective", default="Understand and edit codebase")
    p_compact.add_argument("--provider", default="auto")
    p_compact.add_argument("--parent", default=None)
    p_compact.add_argument("--include-all", action="store_true")

    p_expand = sub.add_parser("expand", help="Expand a short anchor ID, symbol, or path:start-end verbatim")
    p_expand.add_argument("snapshot_id")
    p_expand.add_argument("query")
    p_expand.add_argument("--no-live-check", action="store_true")

    p_search = sub.add_parser("search", help="Search all Plane C symbols, files, and history in a snapshot")
    p_search.add_argument("snapshot_id")
    p_search.add_argument("query")
    p_search.add_argument("--kind", default=None)
    p_search.add_argument("--path-filter", default=None)
    p_search.add_argument("--limit", type=int, default=15)

    p_brief = sub.add_parser("recompact-brief", help="Show single-call recompaction brief for Compaction #2+")
    p_brief.add_argument("parent_snapshot_id")

    p_studio = sub.add_parser("studio", help="Launch interactive GlanceSlice Studio blueprint viewer")
    p_studio.add_argument("--port", type=int, default=8765)

    sub.add_parser("status", help="List saved snapshots")
    sub.add_parser("mcp", help="Run MCP stdio JSON-RPC 2.0 server")

    p_cfg = sub.add_parser("install-config", help="Print Claude Code, Codex CLI, and Cursor MCP/hook configs")
    p_cfg.add_argument("--code-dir", default=str(Path(__file__).resolve().parents[1]))

    sub.add_parser("hook-precompact", help="PreCompact hook helper")
    sub.add_parser("hook-restore", help="SessionStart(compact) hook helper")

    args = parser.parse_args(argv)
    store_root = Path(args.store).resolve()

    if args.cmd == "mcp":
        GlanceSliceMCPServer(store_root).serve_stdio()
        return 0

    if args.cmd == "studio":
        serve_studio(store_root, port=args.port)
        return 0

    if args.cmd == "install-config":
        print(json.dumps(generate_install_configs(args.code_dir, store_root), indent=2))
        return 0

    if args.cmd == "hook-precompact":
        print(format_precompact_stdout(store_root))
        return 0

    if args.cmd == "hook-restore":
        print(format_restore_stdout(store_root))
        return 0

    compactor = GlanceSliceCompactor(store_root)

    if args.cmd == "compact":
        if args.request_json:
            data = json.loads(Path(args.request_json).read_text(encoding="utf-8"))
            req = CompactionRequest.from_dict(data)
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
        manifest = compactor.compact(req)
        print(
            json.dumps(
                {
                    "snapshot_id": manifest["snapshot_id"],
                    "generation": manifest["generation"],
                    "master_map": manifest["master_map"]["path"],
                    "sheets": [s["path"] for s in manifest["sheets"]],
                    "token_accounting": manifest["token_accounting"],
                },
                indent=2,
            )
        )
        return 0

    if args.cmd == "expand":
        res = compactor.store.expand(
            snapshot_id=args.snapshot_id,
            query=args.query,
            check_live_disk=not args.no_live_check,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "search":
        res = compactor.store.search(
            snapshot_id=args.snapshot_id,
            query=args.query,
            kind=args.kind,
            path_filter=args.path_filter,
            limit=args.limit,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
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
