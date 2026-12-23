"""Zero-dependency MCP stdio JSON-RPC 2.0 server for GlanceSlice v2.

Exposes 6 tools:
- glanceslice_compact
- glanceslice_expand
- glanceslice_search
- glanceslice_recompact_brief
- glanceslice_apply_recompact
- glanceslice_status
"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .compactor import GlanceSliceCompactor
from .doctor import run_doctor
from .schema import CompactionRequest, compaction_input_json_schema

PROTOCOL_VERSION = "2024-11-05"


def _default_store_root() -> Path:
    env = os.environ.get("GLANCESLICE_STORE_DIR")
    if env:
        return Path(env).resolve()
    return (Path.home() / ".glanceslice" / "store").resolve()


def _encode_png_b64(path: str | Path) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


class GlanceSliceMCPServer:
    def __init__(self, store_root: str | Path | None = None) -> None:
        self.store_root = Path(store_root).resolve() if store_root else _default_store_root()
        self.compactor = GlanceSliceCompactor(self.store_root)

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "glanceslice_compact",
                "description": (
                    "Compact a coding session into a 3-plane GlanceSlice v2 packet: "
                    "(A) Control plane + verbatim citations + compact grouped index, "
                    "(B) Blueprint Architecture Flowchart Map + break-even gated detail/skeleton sheets (native PNG images), "
                    "(C) Content-addressed lossless anchor store. Pass parent_snapshot_id for Compaction #2+ without image blur."
                ),
                "inputSchema": compaction_input_json_schema(),
            },
            {
                "name": "glanceslice_expand",
                "description": (
                    "Expand any short anchor ID (S04, F02, H01), symbol name, or path:start-end citation "
                    "into exact verbatim lossless source text. Checks live disk SHA-256 hashes and relocates shifted AST symbols."
                ),
                "inputSchema": {
                    "type": "object",
                    "required": ["snapshot_id", "query"],
                    "properties": {
                        "snapshot_id": {"type": "string"},
                        "query": {"type": "string"},
                        "start_line": {"type": "integer", "minimum": 1},
                        "end_line": {"type": "integer", "minimum": 1},
                        "check_live_disk": {"type": "boolean", "default": True},
                    },
                },
            },
            {
                "name": "glanceslice_search",
                "description": (
                    "Search all Plane C symbols, files, signatures, and history blocks in a snapshot "
                    "(including symbols omitted from the compact grouped index) and return exact short IDs."
                ),
                "inputSchema": {
                    "type": "object",
                    "required": ["snapshot_id", "query"],
                    "properties": {
                        "snapshot_id": {"type": "string"},
                        "query": {"type": "string"},
                        "kind": {"type": "string", "enum": ["symbol", "file", "history"]},
                        "path_filter": {"type": "string"},
                        "limit": {"type": "integer", "default": 15},
                    },
                },
            },
            {
                "name": "glanceslice_recompact_brief",
                "description": (
                    "Prepare a single-LLM-call recompaction brief for Compaction #2+. Detects modified files "
                    "on disk since parent_snapshot_id and returns [[CITE:path:start-end|reason]] instructions."
                ),
                "inputSchema": {
                    "type": "object",
                    "required": ["parent_snapshot_id"],
                    "properties": {"parent_snapshot_id": {"type": "string"}},
                },
            },
            {
                "name": "glanceslice_apply_recompact",
                "description": (
                    "Apply a single-LLM-call recompaction containing inline [[CITE:path:start-end|reason]] markers. "
                    "Deterministically verifies cited lines against disk, preserves lineage from Plane C, "
                    "and renders fresh Generation-1 images with zero image-of-image degradation."
                ),
                "inputSchema": {
                    "type": "object",
                    "required": ["parent_snapshot_id", "objective", "llm_summary_with_citations"],
                    "properties": {
                        "parent_snapshot_id": {"type": "string"},
                        "objective": {"type": "string"},
                        "llm_summary_with_citations": {"type": "string"},
                        "decisions": {"type": "array", "items": {"type": "string"}},
                        "open_blockers": {"type": "array", "items": {"type": "string"}},
                        "next_actions": {"type": "array", "items": {"type": "string"}},
                        "file_directives": {"type": "array", "items": {"type": "object"}},
                        "provider_profile": {"type": "string", "default": "auto"},
                    },
                },
            },
            {
                "name": "glanceslice_auto",
                "description": (
                    "Zero-config git-aware compaction: auto-discovers workspace files, auto-promotes git-modified/"
                    "untracked files to VERBATIM, redacts secrets, folds logs/JSON, and emits a 3-plane packet."
                ),
                "inputSchema": {
                    "type": "object",
                    "required": ["workspace_root"],
                    "properties": {
                        "workspace_root": {"type": "string"},
                        "objective": {"type": "string", "default": "Understand, debug, and edit active repository files"},
                        "provider_profile": {"type": "string", "default": "auto"},
                        "parent_snapshot_id": {"type": ["string", "null"]},
                        "max_sheet_pages": {"type": "integer", "default": 3},
                    },
                },
            },
            {
                "name": "glanceslice_compact_transcript",
                "description": (
                    "Ingest a real Claude Code / OpenAI Codex JSONL or Markdown session transcript, deduplicate "
                    "redundant file reads, infer priority tiers automatically, redact secrets, and emit a 3-plane packet."
                ),
                "inputSchema": {
                    "type": "object",
                    "required": ["workspace_root", "transcript_path"],
                    "properties": {
                        "workspace_root": {"type": "string"},
                        "transcript_path": {"type": "string"},
                        "objective": {"type": "string", "default": ""},
                        "provider_profile": {"type": "string", "default": "auto"},
                        "parent_snapshot_id": {"type": ["string", "null"]},
                        "max_sheet_pages": {"type": "integer", "default": 3},
                    },
                },
            },
            {
                "name": "glanceslice_gc",
                "description": "Prune old snapshots and unreferenced content-addressed blobs under disk budget.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "keep_latest": {"type": "integer", "default": 10},
                        "max_store_mb": {"type": "number", "default": 250.0},
                    },
                },
            },
            {
                "name": "glanceslice_doctor",
                "description": "Check dependencies, cross-platform fonts, zero-tofu glyph coverage, git, and store health.",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "glanceslice_status",
                "description": "List saved GlanceSlice snapshots, lineage generations, and store path.",
                "inputSchema": {"type": "object", "properties": {}},
            },
        ]

    def list_prompts(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "glanceslice_compact_now",
                "description": "Guide the coding agent to invoke glanceslice_compact with priority tiers and line citations.",
                "arguments": [
                    {"name": "workspace_root", "description": "Path to workspace", "required": True},
                    {"name": "parent_snapshot_id", "description": "Optional prior snapshot ID for Compaction #2+", "required": False},
                ],
            }
        ]

    def _format_compact_response(self, manifest: dict[str, Any]) -> dict[str, Any]:
        acct = manifest["token_accounting"]
        summary_lines = [
            f"# GlanceSlice v2 Snapshot `{manifest['snapshot_id']}` (Generation {manifest['generation']})",
            f"- Raw tokens: {acct['raw_total_tokens']} -> Compacted: {acct['compacted_total_tokens']} "
            f"({acct['compression_ratio']}x compression, {acct['savings_percent']}% saved)",
            f"- Provider vision costs: {json.dumps(acct['image_tokens_by_provider'])}",
            f"- Master Map: {manifest['master_map']['path']}",
            "",
            "## Plane A — Control Plane",
            json.dumps(manifest["control_plane"], indent=2, ensure_ascii=False),
            "",
            "## Plane C — Active Verbatim Spans",
        ]
        for vb in manifest["verbatim_blocks"]:
            summary_lines.append(f"### {vb['source']} ({vb['reason']})")
            summary_lines.append("```")
            summary_lines.append(vb["content"].rstrip())
            summary_lines.append("```")
        summary_lines.extend(
            [
                "",
                "## Routing Index (`glanceslice_expand(snapshot_id, id)` / `glanceslice_search(snapshot_id, query)`)",
                manifest["compact_index"],
            ]
        )

        content: list[dict[str, Any]] = [
            {"type": "text", "text": "\n".join(summary_lines)},
            {
                "type": "image",
                "data": _encode_png_b64(manifest["master_map"]["path"]),
                "mimeType": "image/png",
            },
        ]
        for sheet in manifest["sheets"]:
            content.append(
                {
                    "type": "image",
                    "data": _encode_png_b64(sheet["path"]),
                    "mimeType": "image/png",
                }
            )
        return {"content": content, "isError": False}

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "glanceslice_compact":
            req = CompactionRequest.from_dict(arguments)
            manifest = self.compactor.compact(req)
            return self._format_compact_response(manifest)

        if name == "glanceslice_apply_recompact":
            manifest = self.compactor.apply_single_call_recompact(
                parent_snapshot_id=str(arguments["parent_snapshot_id"]),
                objective=str(arguments["objective"]),
                llm_summary_with_citations=str(arguments["llm_summary_with_citations"]),
                decisions=arguments.get("decisions"),
                open_blockers=arguments.get("open_blockers"),
                next_actions=arguments.get("next_actions"),
                file_directives=arguments.get("file_directives"),
                provider_profile=str(arguments.get("provider_profile", "auto")),
            )
            return self._format_compact_response(manifest)

        if name == "glanceslice_expand":
            res = self.compactor.store.expand(
                snapshot_id=str(arguments["snapshot_id"]),
                query=str(arguments["query"]),
                start_line=arguments.get("start_line"),
                end_line=arguments.get("end_line"),
                check_live_disk=bool(arguments.get("check_live_disk", True)),
            )
            return {
                "content": [{"type": "text", "text": json.dumps(res, indent=2, ensure_ascii=False)}],
                "isError": res.get("status") == "error",
            }

        if name == "glanceslice_search":
            res = self.compactor.store.search(
                snapshot_id=str(arguments["snapshot_id"]),
                query=str(arguments["query"]),
                kind=arguments.get("kind"),
                path_filter=arguments.get("path_filter"),
                limit=int(arguments.get("limit", 15)),
            )
            return {
                "content": [{"type": "text", "text": json.dumps(res, indent=2, ensure_ascii=False)}],
                "isError": False,
            }

        if name == "glanceslice_recompact_brief":
            brief = self.compactor.prepare_recompaction_brief(str(arguments["parent_snapshot_id"]))
            return {
                "content": [{"type": "text", "text": json.dumps(brief, indent=2, ensure_ascii=False)}],
                "isError": False,
            }

        if name == "glanceslice_auto":
            manifest = self.compactor.auto_compact(
                workspace_root=str(arguments["workspace_root"]),
                objective=str(arguments.get("objective", "Understand, debug, and edit active repository files")),
                provider_profile=str(arguments.get("provider_profile", "auto")),
                parent_snapshot_id=arguments.get("parent_snapshot_id") or None,
                max_sheet_pages=int(arguments.get("max_sheet_pages", 3)),
            )
            return self._format_compact_response(manifest)

        if name == "glanceslice_compact_transcript":
            manifest = self.compactor.compact_transcript(
                workspace_root=str(arguments["workspace_root"]),
                transcript_path=str(arguments["transcript_path"]),
                objective=str(arguments.get("objective", "")),
                provider_profile=str(arguments.get("provider_profile", "auto")),
                parent_snapshot_id=arguments.get("parent_snapshot_id") or None,
                max_sheet_pages=int(arguments.get("max_sheet_pages", 3)),
            )
            return self._format_compact_response(manifest)

        if name == "glanceslice_gc":
            res = self.compactor.store.gc(
                keep_latest=int(arguments.get("keep_latest", 10)),
                max_store_mb=float(arguments.get("max_store_mb", 250.0)),
            )
            return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "isError": False}

        if name == "glanceslice_doctor":
            res = run_doctor(self.store_root)
            return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "isError": not res.get("ok", False)}

        if name == "glanceslice_status":
            payload = {
                "store_root": str(self.store_root),
                "snapshots": self.compactor.store.list_snapshots(),
            }
            return {
                "content": [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=False)}],
                "isError": False,
            }

        raise ValueError(f"Unknown tool: {name}")

    def handle_request(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        if req_id is None:
            return None

        try:
            if method == "initialize":
                return _ok(
                    req_id,
                    {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {"tools": {}, "prompts": {}, "resources": {}},
                        "serverInfo": {"name": "glanceslice", "version": __version__},
                    },
                )
            if method == "ping":
                return _ok(req_id, {})
            if method == "tools/list":
                return _ok(req_id, {"tools": self.list_tools()})
            if method == "tools/call":
                res = self.call_tool(str(params["name"]), dict(params.get("arguments") or {}))
                return _ok(req_id, res)
            if method == "prompts/list":
                return _ok(req_id, {"prompts": self.list_prompts()})
            if method == "prompts/get":
                args = params.get("arguments") or {}
                ws = args.get("workspace_root", ".")
                parent = args.get("parent_snapshot_id")
                parent_line = (
                    f"Pass parent_snapshot_id='{parent}' or use glanceslice_apply_recompact with [[CITE:path:start-end|reason]]."
                    if parent
                    else "This is Compaction #1."
                )
                return _ok(
                    req_id,
                    {
                        "description": "GlanceSlice v2 guided compaction prompt",
                        "messages": [
                            {
                                "role": "user",
                                "content": {
                                    "type": "text",
                                    "text": (
                                        f"Call `glanceslice_compact` for workspace_root='{ws}'. "
                                        "Classify files into VERBATIM, CRISP, GLANCE, or DROP and provide explicit_citations "
                                        f"for exact spans to keep verbatim. {parent_line}"
                                    ),
                                },
                            }
                        ],
                    },
                )
            if method == "resources/list":
                snaps = self.compactor.store.list_snapshots()
                resources = [
                    {
                        "uri": f"glanceslice://snapshots/{s['snapshot_id']}",
                        "name": f"{s['snapshot_id']} (gen {s['generation']})",
                        "mimeType": "application/json",
                    }
                    for s in snaps
                ]
                return _ok(req_id, {"resources": resources})
            if method == "resources/read":
                uri = str(params.get("uri", ""))
                snap_id = uri.rsplit("/", 1)[-1]
                manifest = self.compactor.store.load_snapshot(snap_id)
                return _ok(
                    req_id,
                    {
                        "contents": [
                            {
                                "uri": uri,
                                "mimeType": "application/json",
                                "text": json.dumps(manifest, indent=2, ensure_ascii=False),
                            }
                        ]
                    },
                )
            return _err(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:
            return _err(req_id, -32000, f"{type(exc).__name__}: {exc}")

    def serve_stdio(self) -> None:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                sys.stdout.write(json.dumps(_err(None, -32700, f"Parse error: {exc}")) + "\n")
                sys.stdout.flush()
                continue
            reply = self.handle_request(msg)
            if reply is not None:
                sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
                sys.stdout.flush()


def _ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


if __name__ == "__main__":
    GlanceSliceMCPServer().serve_stdio()
