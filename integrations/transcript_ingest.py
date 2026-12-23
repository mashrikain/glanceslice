"""Real Coding-Agent Session Transcript Ingestor (v3).

Ingests Claude Code `.jsonl`, OpenAI Codex CLI `.jsonl`, generic chat JSON,
and Markdown transcripts:
- Extracts user messages, assistant turns, tool calls/results, and file reads
- Performs projection-only redundant-read deduplication (like Oscerra's
  ObservationCompactor): identical earlier file reads with no intervening edit
  collapse to `[dedup: covered by turn N]`
- Auto-infers `VERBATIM` / `CRISP` / `GLANCE` / `DROP` priority directives from
  recency, edits, errors, and read frequency — zero manual effort required!
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path
from typing import Any

from .schema import FileDirective, HistoryItem, PriorityTier


@dataclasses.dataclass
class ParsedTranscript:
    source_format: str
    total_turns: int
    deduped_reads: int
    inferred_objective: str
    history_items: list[HistoryItem]
    file_directives: list[FileDirective]
    decisions: list[str]
    open_blockers: list[str]
    raw_chars: int


_EDIT_TOOLS = {"Edit", "Write", "apply_patch", "MultiEdit", "str_replace_editor", "edit_file", "write_file"}
_READ_TOOLS = {"Read", "read_file", "view_file"}
_DECISION_RE = re.compile(r"(?i)\b(?:decided|decision|we will|settled on|keeping|must use)\b[^\n.]{5,140}")
_ERROR_RE = re.compile(r"(?i)(?:traceback|assertionerror|typeerror|syntaxerror|error:|failed|exception)")


def _extract_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    parts.append(str(b.get("text", "")))
                elif b.get("type") == "tool_use":
                    parts.append(f"[TOOL_CALL {b.get('name')}] {json.dumps(b.get('input', {}))[:400]}")
                elif b.get("type") == "tool_result":
                    parts.append(f"[TOOL_RESULT] {_extract_content_text(b.get('content', ''))}")
            else:
                parts.append(str(b))
        return "\n".join(p for p in parts if p)
    return str(content or "")


def _parse_jsonl_events(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for ln in raw_text.splitlines():
        s = ln.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                events.append(obj)
        except json.JSONDecodeError:
            continue
    return events


def ingest_transcript(transcript_path: str | Path, *, objective_override: str = "") -> ParsedTranscript:
    p = Path(transcript_path).resolve()
    raw = p.read_text(encoding="utf-8", errors="replace")
    raw_chars = len(raw)

    if p.suffix.lower() == ".jsonl":
        return _ingest_jsonl(raw, raw_chars, objective_override)
    if p.suffix.lower() == ".json":
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                return _ingest_message_list(data, "json_messages", raw_chars, objective_override)
            if isinstance(data, dict) and isinstance(data.get("messages"), list):
                return _ingest_message_list(data["messages"], "json_messages", raw_chars, objective_override)
        except json.JSONDecodeError:
            pass
    return _ingest_markdown(raw, raw_chars, objective_override)


def _ingest_jsonl(raw: str, raw_chars: int, objective_override: str) -> ParsedTranscript:
    events = _parse_jsonl_events(raw)
    messages: list[dict[str, Any]] = []
    read_records: list[tuple[int, str, str]] = []  # (turn_idx, path, range_key)
    edited_files: dict[str, int] = {}
    read_counts: dict[str, int] = {}
    error_files: set[str] = set()
    decisions: list[str] = []
    open_blockers: list[str] = []

    turn_idx = 0
    for ev in events:
        etype = str(ev.get("type", ""))
        # Claude Code JSONL shape: {"type": "user"|"assistant", "message": {"role": ..., "content": ...}}
        if "message" in ev and isinstance(ev["message"], dict):
            role = str(ev["message"].get("role") or etype or "note")
            content = ev["message"].get("content", "")
        # OpenAI Codex CLI shape: {"role": "user"|"assistant"|"tool", "content": ...} or {"type": "function_call", ...}
        elif "role" in ev:
            role = str(ev.get("role"))
            content = ev.get("content", "")
        elif etype in {"function_call", "tool_call"}:
            role = "tool_call"
            tname = str(ev.get("name", "tool"))
            targs = ev.get("arguments") or ev.get("input") or {}
            if isinstance(targs, str):
                try:
                    targs = json.loads(targs)
                except Exception:
                    targs = {"raw": targs[:300]}
            content = f"[TOOL_CALL {tname}] {json.dumps(targs)}"
            if isinstance(targs, dict):
                fpath = str(targs.get("file_path") or targs.get("path") or targs.get("Path") or "")
                if fpath:
                    if tname in _EDIT_TOOLS:
                        edited_files[fpath] = turn_idx
                    elif tname in _READ_TOOLS:
                        rng = f"{targs.get('offset') or targs.get('StartLine') or 1}-{targs.get('limit') or targs.get('EndLine') or 'EOF'}"
                        read_records.append((turn_idx, fpath, rng))
                        read_counts[fpath] = read_counts.get(fpath, 0) + 1
        elif etype in {"function_call_output", "tool_result"}:
            role = "tool_output"
            content = str(ev.get("output") or ev.get("content") or "")
        else:
            continue

        # Also inspect Claude Code content blocks for tool_use
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    tname = str(b.get("name", ""))
                    targs = b.get("input") or {}
                    if isinstance(targs, dict):
                        fpath = str(targs.get("file_path") or targs.get("path") or targs.get("Path") or "")
                        if fpath:
                            if tname in _EDIT_TOOLS:
                                edited_files[fpath] = turn_idx
                            elif tname in _READ_TOOLS:
                                rng = f"{targs.get('offset') or targs.get('StartLine') or 1}-{targs.get('limit') or targs.get('EndLine') or 'EOF'}"
                                read_records.append((turn_idx, fpath, rng))
                                read_counts[fpath] = read_counts.get(fpath, 0) + 1

        txt = _extract_content_text(content).strip()
        if not txt:
            continue
        turn_idx += 1
        messages.append({"turn": turn_idx, "role": role, "text": txt})

        if role == "assistant":
            for m in _DECISION_RE.findall(txt):
                d = m.strip()
                if d not in decisions and len(decisions) < 6:
                    decisions.append(d)
        if _ERROR_RE.search(txt):
            for pm in re.findall(r"([A-Za-z0-9_./\\-]+\.(?:py|js|ts|tsx|go|rs))", txt):
                error_files.add(pm.replace("\\", "/"))
            first_err = next((ln.strip() for ln in txt.splitlines() if _ERROR_RE.search(ln)), "")
            if first_err and len(open_blockers) < 4:
                open_blockers.append(first_err[:160])

    # Projection-only redundant-read deduplication
    last_read_turn: dict[tuple[str, str], int] = {}
    for t_i, fpath, rng in read_records:
        last_read_turn[(fpath, rng)] = t_i

    superseded_turns: dict[int, str] = {}
    deduped = 0
    for t_i, fpath, rng in read_records:
        latest = last_read_turn[(fpath, rng)]
        edited_between = t_i < edited_files.get(fpath, -1) <= latest
        if t_i < latest and not edited_between:
            superseded_turns[t_i] = f"[dedup: read of {Path(fpath).name} ({rng}) superseded by turn {latest}]"
            deduped += 1

    history_items: list[HistoryItem] = []
    for m in messages:
        t_i = m["turn"]
        role = m["role"]
        if t_i in superseded_turns and role in {"tool_output", "user"}:
            history_items.append(
                HistoryItem(
                    item_id=f"T{t_i:02d}",
                    kind="note",
                    title=f"Turn {t_i} (deduped read)",
                    content=superseded_turns[t_i],
                    priority=PriorityTier.DROP,
                    turn_index=t_i,
                )
            )
            continue
        kind = "log" if (role in {"tool_output"} or _ERROR_RE.search(m["text"])) else ("reasoning" if role == "assistant" else "note")
        prio = PriorityTier.CRISP if t_i >= max(1, len(messages) - 2) else PriorityTier.GLANCE
        history_items.append(
            HistoryItem(
                item_id=f"T{t_i:02d}",
                kind=kind,
                title=f"T{t_i} {role.upper()}",
                content=m["text"],
                priority=prio,
                turn_index=t_i,
            )
        )

    # Auto-infer file priorities
    directives: list[FileDirective] = []
    seen_f: set[str] = set()
    for fp, last_ed in sorted(edited_files.items(), key=lambda kv: -kv[1]):
        seen_f.add(fp)
        directives.append(FileDirective(path=fp, priority=PriorityTier.VERBATIM, reason=f"Edited at turn {last_ed}"))
    for fp in sorted(error_files):
        if fp not in seen_f:
            seen_f.add(fp)
            directives.append(FileDirective(path=fp, priority=PriorityTier.CRISP, reason="Referenced in error/trace"))
    for fp, cnt in sorted(read_counts.items(), key=lambda kv: -kv[1]):
        if fp not in seen_f:
            seen_f.add(fp)
            tier = PriorityTier.CRISP if cnt >= 2 else PriorityTier.GLANCE
            directives.append(FileDirective(path=fp, priority=tier, reason=f"Read {cnt}x during session"))

    inferred_obj = objective_override
    if not inferred_obj:
        first_user = next((m["text"] for m in messages if m["role"] == "user"), "")
        inferred_obj = first_user.splitlines()[0][:180] if first_user else "Continue coding session"

    return ParsedTranscript(
        source_format="jsonl",
        total_turns=len(messages),
        deduped_reads=deduped,
        inferred_objective=inferred_obj,
        history_items=history_items,
        file_directives=directives,
        decisions=decisions,
        open_blockers=open_blockers,
        raw_chars=raw_chars,
    )


def _ingest_message_list(msgs: list[dict[str, Any]], fmt: str, raw_chars: int, objective_override: str) -> ParsedTranscript:
    lines = [json.dumps(m, ensure_ascii=False) for m in msgs if isinstance(m, dict)]
    parsed = _ingest_jsonl("\n".join(lines), raw_chars, objective_override)
    parsed.source_format = fmt
    return parsed


def _ingest_markdown(raw: str, raw_chars: int, objective_override: str) -> ParsedTranscript:
    parts = re.split(r"(?m)^(#{1,3}\s+.+)$", raw)
    items: list[HistoryItem] = []
    idx = 0
    decisions: list[str] = []
    blockers: list[str] = []
    i = 1 if len(parts) > 1 else 0
    while i < len(parts):
        if len(parts) > 1:
            hdr = parts[i].lstrip("#").strip()
            body = parts[i + 1].strip() if i + 1 < len(parts) else ""
            i += 2
        else:
            hdr = "Session Transcript"
            body = parts[i].strip()
            i += 1
        if not body:
            continue
        idx += 1
        kind = "log" if _ERROR_RE.search(body) else "note"
        items.append(HistoryItem(f"T{idx:02d}", kind, hdr[:48], body, PriorityTier.GLANCE, idx))
        for m in _DECISION_RE.findall(body):
            if m.strip() not in decisions and len(decisions) < 6:
                decisions.append(m.strip())
        if _ERROR_RE.search(body) and len(blockers) < 4:
            first_e = next((ln.strip() for ln in body.splitlines() if _ERROR_RE.search(ln)), "")
            if first_e:
                blockers.append(first_e[:160])

    obj = objective_override or (items[0].content.splitlines()[0][:180] if items else "Continue session")
    return ParsedTranscript(
        source_format="markdown",
        total_turns=idx,
        deduped_reads=0,
        inferred_objective=obj,
        history_items=items,
        file_directives=[],
        decisions=decisions,
        open_blockers=blockers,
        raw_chars=raw_chars,
    )
