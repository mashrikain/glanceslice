"""Structured compaction schema and data models for GlanceSlice.

The calling coding agent supplies its live working intuition through
CompactionRequest: objective, decisions, open blockers, per-file priority
tiers (VERBATIM / CRISP / GLANCE / DROP), explicit verbatim line citations,
and non-code session history/logs.
"""

from __future__ import annotations

import dataclasses
from enum import Enum
from typing import Any


class PriorityTier(str, Enum):
    VERBATIM = "VERBATIM"  # Pin exact lossless text in active context
    CRISP = "CRISP"        # Large-type visual detail + full AST anchors
    GLANCE = "GLANCE"      # Compact visual gist + structural map node
    DROP = "DROP"          # Superseded noise; excluded from active map/sheets


class ProviderProfile(str, Enum):
    CLAUDE = "claude"            # 28x28 patches, 1568px standard cap
    CLAUDE_HIGH = "claude_high"  # 28x28 patches, 2576px high-res cap
    OPENAI = "openai"            # 512x512 tiles (2048 box -> 768 shortest side)
    OPENAI_PATCH = "openai_patch"  # 32x32 patches (1536 patch cap)
    GEMINI = "gemini"            # High-res 4K/8K (~1100 tokens/page)
    AUTO = "auto"                # Balanced cross-provider default (1568px crisp)


@dataclasses.dataclass
class CitationSpec:
    path: str
    start_line: int
    end_line: int
    reason: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CitationSpec":
        return cls(
            path=str(data["path"]),
            start_line=max(1, int(data["start_line"])),
            end_line=max(1, int(data["end_line"])),
            reason=str(data.get("reason", "")),
        )


@dataclasses.dataclass
class FileDirective:
    path: str
    priority: PriorityTier = PriorityTier.CRISP
    reason: str = ""
    focus_symbols: list[str] = dataclasses.field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FileDirective":
        raw_tier = str(data.get("priority", "CRISP")).upper()
        tier = PriorityTier(raw_tier) if raw_tier in PriorityTier._value2member_map_ else PriorityTier.CRISP
        return cls(
            path=str(data["path"]),
            priority=tier,
            reason=str(data.get("reason", "")),
            focus_symbols=[str(s) for s in data.get("focus_symbols", [])],
        )


@dataclasses.dataclass
class HistoryItem:
    item_id: str
    kind: str  # "decision", "reasoning", "tool_output", "log", "error", "note"
    title: str
    content: str
    priority: PriorityTier = PriorityTier.GLANCE
    turn_index: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any], idx: int = 0) -> "HistoryItem":
        raw_tier = str(data.get("priority", "GLANCE")).upper()
        tier = PriorityTier(raw_tier) if raw_tier in PriorityTier._value2member_map_ else PriorityTier.GLANCE
        return cls(
            item_id=str(data.get("item_id") or f"H{idx + 1:02d}"),
            kind=str(data.get("kind", "note")),
            title=str(data.get("title", f"History item {idx + 1}")),
            content=str(data.get("content", "")),
            priority=tier,
            turn_index=int(data.get("turn_index", idx)),
        )


@dataclasses.dataclass
class CompactionRequest:
    workspace_root: str
    objective: str
    current_state: str = ""
    decisions: list[str] = dataclasses.field(default_factory=list)
    open_blockers: list[str] = dataclasses.field(default_factory=list)
    next_actions: list[str] = dataclasses.field(default_factory=list)
    file_directives: list[FileDirective] = dataclasses.field(default_factory=list)
    explicit_citations: list[CitationSpec] = dataclasses.field(default_factory=list)
    history_items: list[HistoryItem] = dataclasses.field(default_factory=list)
    provider_profile: ProviderProfile = ProviderProfile.AUTO
    parent_snapshot_id: str | None = None
    include_unlisted_workspace_files: bool = False
    max_verbatim_tokens: int = 4000
    max_sheet_pages: int = 4

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CompactionRequest":
        raw_profile = str(data.get("provider_profile", "auto")).lower()
        profile = (
            ProviderProfile(raw_profile)
            if raw_profile in ProviderProfile._value2member_map_
            else ProviderProfile.AUTO
        )
        return cls(
            workspace_root=str(data["workspace_root"]),
            objective=str(data.get("objective", "")),
            current_state=str(data.get("current_state", "")),
            decisions=[str(x) for x in data.get("decisions", [])],
            open_blockers=[str(x) for x in data.get("open_blockers", [])],
            next_actions=[str(x) for x in data.get("next_actions", [])],
            file_directives=[FileDirective.from_dict(x) for x in data.get("file_directives", [])],
            explicit_citations=[CitationSpec.from_dict(x) for x in data.get("explicit_citations", [])],
            history_items=[
                HistoryItem.from_dict(x, idx=i)
                for i, x in enumerate(data.get("history_items", []))
            ],
            provider_profile=profile,
            parent_snapshot_id=data.get("parent_snapshot_id") or None,
            include_unlisted_workspace_files=bool(data.get("include_unlisted_workspace_files", False)),
            max_verbatim_tokens=int(data.get("max_verbatim_tokens", 4000)),
            max_sheet_pages=int(data.get("max_sheet_pages", 4)),
        )


@dataclasses.dataclass
class AnchorRecord:
    short_id: str
    anchor_id: str
    kind: str  # "symbol", "file", "citation", "history"
    path: str
    qualified_name: str
    line_start: int
    line_end: int
    byte_start: int
    byte_end: int
    file_sha256: str
    span_sha256: str
    signature: str
    priority: str
    text_tokens: int
    sheet_ref: str | None = None
    bbox: list[int] | None = None  # [x, y, w, h] on rendered image

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def compaction_input_json_schema() -> dict[str, Any]:
    """JSON Schema exposed by the MCP server so coding agents supply rich intuition."""
    return {
        "type": "object",
        "required": ["workspace_root", "objective"],
        "properties": {
            "workspace_root": {
                "type": "string",
                "description": "Absolute path to the repository or workspace root.",
            },
            "objective": {
                "type": "string",
                "description": "What the agent is currently trying to accomplish.",
            },
            "current_state": {
                "type": "string",
                "description": "Concise summary of progress so far.",
            },
            "decisions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Key architectural or debugging decisions already settled.",
            },
            "open_blockers": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Unresolved bugs, failing tests, or open questions.",
            },
            "next_actions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Immediate next steps after compaction.",
            },
            "file_directives": {
                "type": "array",
                "description": (
                    "Agent's priority intuition per file in working context. "
                    "VERBATIM = keep exact text pinned; CRISP = high-res visual detail + AST anchors; "
                    "GLANCE = compact gist visual map; DROP = superseded noise."
                ),
                "items": {
                    "type": "object",
                    "required": ["path", "priority"],
                    "properties": {
                        "path": {"type": "string"},
                        "priority": {
                            "type": "string",
                            "enum": ["VERBATIM", "CRISP", "GLANCE", "DROP"],
                        },
                        "reason": {"type": "string"},
                        "focus_symbols": {"type": "array", "items": {"type": "string"}},
                    },
                },
            },
            "explicit_citations": {
                "type": "array",
                "description": "Exact file:start_line-end_line ranges that MUST stay verbatim in active context.",
                "items": {
                    "type": "object",
                    "required": ["path", "start_line", "end_line"],
                    "properties": {
                        "path": {"type": "string"},
                        "start_line": {"type": "integer", "minimum": 1},
                        "end_line": {"type": "integer", "minimum": 1},
                        "reason": {"type": "string"},
                    },
                },
            },
            "history_items": {
                "type": "array",
                "description": "Non-code session history, tool outputs, stack traces, or logs to compact visually.",
                "items": {
                    "type": "object",
                    "required": ["title", "content"],
                    "properties": {
                        "item_id": {"type": "string"},
                        "kind": {
                            "type": "string",
                            "enum": ["decision", "reasoning", "tool_output", "log", "error", "note"],
                        },
                        "title": {"type": "string"},
                        "content": {"type": "string"},
                        "priority": {
                            "type": "string",
                            "enum": ["VERBATIM", "CRISP", "GLANCE", "DROP"],
                        },
                        "turn_index": {"type": "integer"},
                    },
                },
            },
            "provider_profile": {
                "type": "string",
                "enum": ["auto", "claude", "claude_high", "openai", "openai_patch", "gemini"],
                "default": "auto",
                "description": "Vision tokenizer target for optimal canvas sizing.",
            },
            "parent_snapshot_id": {
                "type": ["string", "null"],
                "description": (
                    "Previous GlanceSlice snapshot ID when performing a 2nd/3rd/Nth compaction. "
                    "Re-synthesizes fresh pixels from lossless ground truth—never compresses an image of an image."
                ),
            },
            "include_unlisted_workspace_files": {
                "type": "boolean",
                "default": False,
                "description": "Also scan unlisted source files under workspace_root as GLANCE context.",
            },
            "max_verbatim_tokens": {"type": "integer", "default": 4000},
            "max_sheet_pages": {"type": "integer", "default": 4},
        },
    }
