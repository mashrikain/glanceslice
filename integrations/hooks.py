"""Real lifecycle hooks for Claude Code & OpenAI Codex CLI (v3).

1. `PreCompact` (`handle_precompact_event`): reads Claude Code/Codex JSON payload
   from stdin (`transcript_path`, `cwd`, `session_id`), runs real GlanceSlice
   transcript compaction automatically into the store, and prints crisp steering
   instructions + exact `snapshot_id` + short anchor manifest to stdout.
2. `PreToolUse` (`handle_pretooluse_read_guard`): intercepts raw `Read` / `read_file`
   calls on large files (> `max_raw_lines`, default 600) with no tight line range,
   and returns `permissionDecision: "deny"` steering the agent to `glanceslice_auto`
   or `glanceslice_expand` (saving 10k-35k wasted tokens per accidental dump!).
3. `SessionStart(matcher="compact")` (`format_restore_stdout`): re-injects latest
   snapshot control plane, open blockers, and compact index right after compaction.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .anchor_store import AnchorStore


def generate_install_configs(code_dir: str | Path, store_dir: str | Path) -> dict[str, Any]:
    code_abs = str(Path(code_dir).resolve())
    store_abs = str(Path(store_dir).resolve())
    py = sys.executable

    env = {
        "PYTHONPATH": code_abs,
        "GLANCESLICE_STORE_DIR": store_abs,
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    claude_mcp = {
        "mcpServers": {
            "glanceslice": {
                "command": py,
                "args": ["-m", "glanceslice.mcp_server"],
                "env": env,
            }
        }
    }

    claude_hooks = {
        "hooks": {
            "PreCompact": [
                {"command": f'"{py}" -m glanceslice.cli --store "{store_abs}" hook-precompact'}
            ],
            "PreToolUse": [
                {
                    "matcher": "Read",
                    "command": f'"{py}" -m glanceslice.cli --store "{store_abs}" hook-pretooluse --max-lines 600',
                }
            ],
            "SessionStart": [
                {
                    "matcher": "compact",
                    "command": f'"{py}" -m glanceslice.cli --store "{store_abs}" hook-restore',
                }
            ],
        }
    }

    codex_toml = (
        "[mcp_servers.glanceslice]\n"
        f'command = "{py.replace(chr(92), "/")}"\n'
        'args = ["-m", "glanceslice.mcp_server"]\n'
        "[mcp_servers.glanceslice.env]\n"
        f'PYTHONPATH = "{code_abs.replace(chr(92), "/")}"\n'
        f'GLANCESLICE_STORE_DIR = "{store_abs.replace(chr(92), "/")}"\n'
        'PYTHONDONTWRITEBYTECODE = "1"\n'
    )

    return {
        "claude_code_mcp_json": claude_mcp,
        "claude_code_hooks_json": claude_hooks,
        "codex_config_toml": codex_toml,
        "cursor_mcp_json": claude_mcp,
        "antigravity_mcp_json": claude_mcp,
    }


def handle_precompact_event(store_dir: str | Path, stdin_payload: dict[str, Any] | None = None) -> str:
    """Auto-compact `transcript_path` when Claude Code / Codex fires PreCompact."""
    from .compactor import GlanceSliceCompactor

    payload = stdin_payload or {}
    tpath = payload.get("transcript_path")
    cwd = payload.get("cwd") or "."
    if tpath and Path(str(tpath)).exists():
        comp = GlanceSliceCompactor(store_dir)
        manifest = comp.compact_transcript(
            workspace_root=str(cwd),
            transcript_path=str(tpath),
            provider_profile=str(payload.get("provider_profile", "claude")),
        )
        sid = manifest["snapshot_id"]
        acct = manifest["token_accounting"]
        return (
            f"GLANCESLICE PRECOMPACT SAVED `{sid}` (Gen {manifest['generation']}, "
            f"{acct['raw_total_tokens']}t -> {acct['compacted_total_tokens']}t, {acct['compression_ratio']}x):\n"
            "Preserve exact snapshot_id and short IDs (S##/F##/H##) in the summary. "
            "Do NOT transcribe large code blocks into prose; call `glanceslice_expand(snapshot_id, id)` for verbatim lines.\n"
            f"Index:\n{manifest['compact_index']}"
        )

    return (
        "GLANCESLICE PRECOMPACT REMINDER:\n"
        "Preserve exact GlanceSlice snapshot_id and short anchor IDs (S##, F##, H##) in the compacted summary. "
        "Do NOT transcribe large code blocks into lossy summary prose; instead keep objective, settled decisions, "
        f"open blockers, and active anchor IDs. Store: {Path(store_dir).resolve()}"
    )


def handle_pretooluse_read_guard(event: dict[str, Any], *, max_lines: int = 600) -> dict[str, Any]:
    """Block accidental giant raw file reads, steering agent to GlanceSlice instead."""
    tool_name = str(event.get("tool_name") or event.get("name") or "")
    tool_input = event.get("tool_input") or event.get("input") or {}
    if tool_name not in {"Read", "read_file", "view_file"}:
        return {"decision": "allow"}

    # Allow targeted slice reads (explicit small line limit / range)
    limit = tool_input.get("limit")
    if isinstance(limit, int) and 0 < limit <= max_lines:
        return {"decision": "allow"}
    start_ln = tool_input.get("StartLine")
    end_ln = tool_input.get("EndLine")
    if isinstance(start_ln, int) and isinstance(end_ln, int) and (end_ln - start_ln + 1) <= max_lines:
        return {"decision": "allow"}

    fpath_raw = tool_input.get("file_path") or tool_input.get("path") or tool_input.get("Path")
    if not fpath_raw:
        return {"decision": "allow"}
    p = Path(str(fpath_raw))
    if not p.exists() or not p.is_file():
        return {"decision": "allow"}
    try:
        line_count = sum(1 for _ in p.open("r", encoding="utf-8", errors="replace"))
    except OSError:
        return {"decision": "allow"}

    if line_count > max_lines:
        return {
            "decision": "deny",
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    f"GlanceSlice Guard: `{p.name}` has {line_count} lines (>{max_lines}). "
                    "Avoid burning 10k-35k tokens on a full raw read. Call `glanceslice_auto` (or `glanceslice_compact`) "
                    "to map the file visually, or pass an explicit small line range (e.g. StartLine/EndLine <= 600)."
                ),
            },
        }
    return {"decision": "allow"}


def format_precompact_stdout(store_dir: str | Path) -> str:
    return handle_precompact_event(store_dir, None)


def format_restore_stdout(store_dir: str | Path) -> str:
    store = AnchorStore(store_dir)
    snaps = store.list_snapshots()
    if not snaps:
        return "GlanceSlice: no saved snapshots yet."
    latest = snaps[-1]
    manifest = store.load_snapshot(latest["snapshot_id"])
    return (
        f"GLANCESLICE RESTORED SNAPSHOT `{latest['snapshot_id']}` (Gen {latest['generation']}):\n"
        f"Objective: {manifest['control_plane'].get('objective', '')}\n"
        f"Open Blockers: {json.dumps(manifest['control_plane'].get('open_blockers', []))}\n"
        f"Master Map: {manifest['master_map']['path']}\n"
        f"Compact Index:\n{manifest['compact_index']}"
    )
