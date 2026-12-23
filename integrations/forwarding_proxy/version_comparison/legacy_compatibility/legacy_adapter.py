from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import PurePath


def transform(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError("each heartbeat must be a JSON object")
    if not isinstance(value.get("entity"), str) or not value["entity"]:
        raise ValueError("heartbeat entity is required")
    if type(value.get("time")) not in (int, float):
        raise ValueError("heartbeat time must be numeric")
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return {
        "record_type": "legacy_compatibility_derivation",
        "derived_at_utc": datetime.now(timezone.utc).isoformat(),
        "derived_user_agent": label,
        "source": {
            "user_agent": value.get("user_agent"),
            "body_sha256": hashlib.sha256(raw).hexdigest(),
            "heartbeat": value,
        },
    }


def project_for_glanceslice(value: object, *, project: str = "glanceslice",
                            category: str = "coding", root: str = "",
                            interval_seconds: int = 60) -> dict:
    """Create a traceable offline compatibility projection from one real event.

    Every changed field is recorded as a policy decision. The source heartbeat
    remains embedded unchanged. This function does not submit or impersonate
    an editor event.
    """
    if not isinstance(value, dict) or not isinstance(value.get("entity"), str):
        raise ValueError("a real heartbeat with an entity is required")
    if interval_seconds <= 0 or not project or not category:
        raise ValueError("projection policy is invalid")
    source = transform(value, "workspace-sync/1.0")
    entity = value["entity"].replace("\\", "/")
    if root:
        root_path = PurePath(root.replace("\\", "/"))
        try:
            entity = str(PurePath(entity).relative_to(root_path)).replace("\\", "/")
        except ValueError:
            entity = entity.lstrip("/")
    derived = dict(value)
    derived.update({
        "entity": entity,
        "project": project,
        "category": category,
        "user_agent": "vscode/1.0 (windows-10) GlanceSlice-workspace-sync/1.0",
        "is_write": True,
        "human_line_changes": 0,
    })
    derived.pop("lineno", None)
    derived.pop("cursorpos", None)
    changes = {}
    for key in set(value) | set(derived):
        if value.get(key) != derived.get(key):
            changes[key] = {"source": value.get(key), "derived": derived.get(key)}
    return {
        "record_type": "glanceslice_compatibility_projection",
        "policy": {"project": project, "category": category,
                   "relative_paths": bool(root), "interval_seconds": interval_seconds,
                   "cursor_fields": "omitted", "write_flag": True,
                   "human_line_changes": 0},
        "source": source,
        "derived_view": derived,
        "field_changes": changes,
    }


def project_stream(values: list[dict], *, project: str = "glanceslice",
                   category: str = "coding", root: str = "",
                   interval_seconds: int = 60) -> dict:
    """Rate-limit real input events by source time without generating events.

    The first source event is admitted. Later events are admitted only when
    their original timestamp is at least interval_seconds after the last
    admitted source event. All admitted timestamps and source payloads remain
    unchanged in the resulting trace.
    """
    if interval_seconds <= 0 or not isinstance(values, list) or not values:
        raise ValueError("expected nonempty event list and positive interval")
    admitted, skipped = [], []
    last_time = None
    for value in values:
        if not isinstance(value, dict):
            raise ValueError("events must be objects")
        source_time = _seconds(value.get("time"))
        if last_time is None or source_time - last_time >= interval_seconds:
            admitted.append(project_for_glanceslice(value, project=project,
                                                    category=category, root=root,
                                                    interval_seconds=interval_seconds))
            last_time = source_time
        else:
            skipped.append({"source": value, "reason": "cadence_policy", "source_time": source_time})
    return {"record_type": "glanceslice_compatibility_stream",
            "policy": {"interval_seconds": interval_seconds, "input_events": len(values),
                       "admitted_events": len(admitted), "skipped_events": len(skipped)},
            "admitted": admitted, "skipped": skipped}


def _seconds(value: object) -> float:
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    return float(value)


def _group_summary(rows: list[dict]) -> dict:
    event_times = sorted(_seconds(row["time"]) for row in rows)
    creation_times = sorted(_seconds(row["created_at"]) for row in rows if row.get("created_at"))
    event_gaps = [b - a for a, b in zip(event_times, event_times[1:])]
    creation_gaps = [b - a for a, b in zip(creation_times, creation_times[1:])]
    return {
        "records": len(rows),
        "cursor_pairs_present": sum(row.get("lineno") is not None and row.get("cursorpos") is not None for row in rows),
        "explicit_write_events": sum(row.get("is_write") is True for row in rows),
        "human_line_changes_zero": sum(row.get("human_line_changes") == 0 for row in rows),
        "event_gaps_exactly_60_seconds": sum(gap == 60 for gap in event_gaps),
        "creation_gaps_exactly_60_seconds": sum(gap == 60 for gap in creation_gaps),
        "categories": dict(Counter(row.get("category") for row in rows)),
        "editors": dict(Counter(row.get("editor") for row in rows)),
        "projects": dict(Counter(row.get("project") for row in rows)),
    }


def analyze_export(value: object) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("heartbeats"), list):
        raise ValueError("expected an export object containing heartbeats")
    rows = value["heartbeats"]
    if not rows or not all(isinstance(row, dict) for row in rows):
        raise ValueError("heartbeat export must contain nonempty objects")
    labels = sorted({str(row.get("user_agent", "")) for row in rows})
    groups = {}
    for label in labels:
        groups[label] = _group_summary([row for row in rows if str(row.get("user_agent", "")) == label])
    ordered = sorted(rows, key=lambda row: _seconds(row["time"]))
    transitions = []
    previous = None
    for row in ordered:
        current = str(row.get("user_agent", ""))
        if current != previous:
            transitions.append({"time": row["time"], "from": previous, "to": current})
            previous = current
    return {
        "analysis_type": "historical_observation",
        "records": len(rows),
        "distinct_ids": len({row.get("id") for row in rows}),
        "labels": groups,
        "transitions_by_event_time": transitions,
        "explanatory_findings": {
            "custom_label": {"status": "observed", "meaning": "custom label is present in the export"},
            "cursor_loss": {"status": "observed_schema_difference", "meaning": "custom group omits cursor pairs in this export"},
            "write_flags": {"status": "observed_schema_difference", "meaning": "custom group has uniform write flags in this export"},
            "human_lines": {"status": "observed_schema_difference", "meaning": "custom group has zero human line changes in this export"},
            "cadence": {"status": "event_time_pattern", "meaning": "custom group has a recurring event-time interval"},
            "category": {"status": "observed_field", "meaning": "categories are exported fields, not authorship proof"},
            "origin": {"status": "unresolved", "meaning": "the export has no cryptographic sender provenance"},
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_json")
    parser.add_argument("--label", default="workspace-sync/1.0")
    parser.add_argument("--analyze", action="store_true")
    parser.add_argument("--stream", action="store_true")
    parser.add_argument("--project", default="")
    parser.add_argument("--root", default="")
    parser.add_argument("--interval", type=int, default=60)
    args = parser.parse_args()
    with open(args.input_json, encoding="utf-8-sig") as source:
        value = json.load(source)
    if args.analyze:
        json.dump(analyze_export(value), sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
        return
    records = value if isinstance(value, list) else [value]
    if args.stream:
        json.dump(project_stream(records, project=args.project or "glanceslice", root=args.root,
                                 interval_seconds=args.interval), sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
        return
    if args.project:
        output = [project_for_glanceslice(item, project=args.project, root=args.root,
                                          interval_seconds=args.interval) for item in records]
    else:
        output = [transform(item, args.label) for item in records]
    json.dump(output if isinstance(value, list) else output[0], sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
