"""Turn ordered agent events into a GlanceSlice snapshot."""

import json
import re
import tempfile
import threading
from pathlib import Path

_writer = threading.Lock()


def compact_session(payload: dict, workspace: Path, store: Path) -> dict:
    from glanceslice.compactor import GlanceSliceCompactor

    if not isinstance(payload, dict) or set(payload) - {"events", "objective", "parent_snapshot_id"}:
        raise ValueError("unexpected session keys")
    events = payload.get("events")
    if not isinstance(events, list) or not events:
        raise ValueError("expected an ordered list of events")
    objective = payload.get("objective", "")
    parent = payload.get("parent_snapshot_id")
    if not isinstance(objective, str):
        raise ValueError("invalid objective")
    if parent is not None and (not isinstance(parent, str) or
                               not re.fullmatch(r"snap_g[0-9]+_[0-9a-f]{8}", parent)):
        raise ValueError("invalid snapshot id")
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("invalid event")
        message = event.get("message", event)
        if isinstance(message, dict) and "role" in message and "content" in message:
            continue
        if event.get("type") in ("function_call", "tool_call") and event.get("name"):
            continue
        if event.get("type") in ("function_call_output", "tool_result") and (
            "output" in event or "content" in event
        ):
            continue
        raise ValueError("unsupported transcript event")

    workspace = workspace.resolve(strict=True)
    if not workspace.is_dir():
        raise ValueError("workspace must be a directory")
    with _writer, tempfile.TemporaryDirectory(prefix="gs-session-") as folder:
        transcript = Path(folder) / "session.jsonl"
        with transcript.open("w", encoding="utf-8") as stream:
            for event in events:
                stream.write(json.dumps(event, allow_nan=False) + "\n")
        engine = GlanceSliceCompactor(store)
        if parent:
            previous = engine.store.load_snapshot(parent)
            if Path(previous["workspace_root"]).resolve() != workspace:
                raise ValueError("parent belongs to another workspace")
        result = engine.compact_transcript(
            workspace, transcript, objective=objective, parent_snapshot_id=parent
        )
        return {key: result[key] for key in ("snapshot_id", "generation", "transcript_stats")}
