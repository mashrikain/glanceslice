from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3

FIELDS = ("entity", "project", "category", "is_write", "lines", "human_line_changes", "user_agent", "type", "machine", "operating_system", "editor")

def epoch(value: object) -> float:
    if isinstance(value, str):
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("timestamp has no timezone")
        return stamp.timestamp()
    return float(value)

def fingerprint(row: dict) -> tuple:
    values = [row.get(field) for field in FIELDS]
    values[-1] = str(values[-1]).casefold()
    return (int(epoch(row["time"])), *values)

def read_journal(path: Path, name: str) -> tuple[list[dict], dict]:
    digest = hashlib.sha256()
    records = []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        query = """SELECT o.id, o.revision_id, o.payload, o.written_at, o.uploaded_at,
                   r.path, r.started_at, r.finished_at
                   FROM playback_outbox AS o LEFT JOIN revisions AS r ON r.id = o.revision_id
                   WHERE o.uploaded_at IS NOT NULL ORDER BY o.id"""
        for row in db.execute(query):
            oid, revision_id, payload, written_at, uploaded_at, path, started, finished = row
            digest.update(json.dumps(list(row), ensure_ascii=False, default=str).encode())
            records.append({"journal": name, "outbox_id": oid, "revision_id": revision_id,
                "event": json.loads(payload), "written_at": written_at, "uploaded_at": uploaded_at,
                "revision_path": path, "revision_started_at": started, "revision_finished_at": finished})
    return records, {"uploaded": len(records), "query_sha256": digest.hexdigest()}

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--journal", action="append", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    raw = args.export.read_bytes()
    rows = json.loads(raw.decode("utf-8-sig"))["heartbeats"]
    if len({row["id"] for row in rows}) != len(rows):
        parser.error("heartbeat export contains repeated IDs")
    candidates = defaultdict(list)
    for index, row in enumerate(rows):
        candidates[fingerprint(row)].append(index)
    all_records, journal_info = [], {}
    for index, path in enumerate(args.journal, start=1):
        records, info = read_journal(path, f"J{index}")
        all_records.extend(records)
        journal_info[f"J{index}"] = info
    matches = defaultdict(list)
    for record in all_records:
        matches[fingerprint(record["event"])].append(record)
    details, totals = [], Counter()
    for row in rows:
        possible = matches.get(fingerprint(row), [])
        if len(possible) == 1 and len(candidates[fingerprint(row)]) == 1:
            record = possible[0]
            revision_path = str(record["revision_path"] or "").replace("\\", "/").casefold()
            entity = str(row["entity"]).replace("\\", "/").casefold()
            written = float(record["written_at"])
            start = epoch(record["revision_started_at"]) if record["revision_started_at"] else None
            finish = epoch(record["revision_finished_at"]) if record["revision_finished_at"] else None
            detail = {"export_id": row["id"], "result": "unique_payload_match", "journal": record["journal"],
                "outbox_id": record["outbox_id"], "revision_id": record["revision_id"],
                "revision_path_matches": entity == revision_path,
                "written_time_matches": abs(written - epoch(record["event"]["time"])) <= 0.00051,
                "within_revision": start is not None and finish is not None and start <= written <= finish,
                "cursor_keys_absent": "lineno" not in record["event"] and "cursorpos" not in record["event"]}
            totals["unique_payload_match"] += 1
        elif "workspace-sync" in str(row.get("user_agent", "")).casefold():
            detail = {"export_id": row["id"], "result": "unmatched_workspace_sync"}
            totals["unmatched_workspace_sync"] += 1
        elif "vscode-hackatime/" in str(row.get("user_agent", "")).casefold():
            detail = {"export_id": row["id"], "result": "native_label_candidate"}
            totals["native_label_candidate"] += 1
        else:
            detail = {"export_id": row["id"], "result": "unmatched_other"}
            totals["unmatched_other"] += 1
        details.append(detail)
    report = {"export_sha256": hashlib.sha256(raw).hexdigest(), "export_rows": len(rows),
        "journals": journal_info, "totals": totals,
        "unique_journal_matches": Counter(d["journal"] for d in details if d["result"] == "unique_payload_match"),
        "checks": {key: sum(d.get(key, False) for d in details) for key in ("revision_path_matches", "written_time_matches", "within_revision", "cursor_keys_absent")},
        "interpretation": {"unique_payload_match": "payload agrees with an uploaded journal record", "native_label_candidate": "claimed native label without journal match", "authorship": "not established by the matcher"},
        "rows": details}
    print(json.dumps({key: value for key, value in report.items() if key != "rows"}, indent=2, default=dict))
    if args.report:
        with args.report.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2, default=dict)

if __name__ == "__main__":
    main()
