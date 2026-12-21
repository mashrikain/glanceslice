"""Zero-hack integration configs & lifecycle hook generators for Claude Code, Codex CLI, and Cursor."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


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
                {
                    "command": f'"{py}" -m glanceslice.cli hook-precompact'
                }
            ],
            "SessionStart": [
                {
                    "matcher": "compact",
                    "command": f'"{py}" -m glanceslice.cli hook-restore'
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
    }


def format_precompact_stdout(store_dir: str | Path) -> str:
    """Emit crisp steering instructions printed to stdout by a PreCompact hook."""
    return (
        "GLANCESLICE PRECOMPACT REMINDER:\n"
        "Preserve exact GlanceSlice snapshot_id and short anchor IDs (S##, F##, H##) in the compacted summary. "
        "Do NOT transcribe large code blocks into lossy summary prose; instead keep only objective, settled "
        "decisions, open blockers, and active anchor IDs, then call `glanceslice_expand(snapshot_id, id)` "
        f"after compaction for verbatim source. Store: {Path(store_dir).resolve()}"
    )


def format_restore_stdout(store_dir: str | Path) -> str:
    """Emit latest snapshot restoration header for SessionStart(compact) hook."""
    from .anchor_store import AnchorStore

    store = AnchorStore(store_dir)
    snaps = store.list_snapshots()
    if not snaps:
        return "GlanceSlice: no saved snapshots yet."
    latest = snaps[-1]
    manifest = store.load_snapshot(latest["snapshot_id"])
    return (
        f"GLANCESLICE RESTORED SNAPSHOT `{latest['snapshot_id']}` (Gen {latest['generation']}):\n"
        f"Objective: {manifest['control_plane'].get('objective', '')}\n"
        f"Master Map: {manifest['master_map']['path']}\n"
        f"Compact Index:\n{manifest['compact_index']}"
    )
