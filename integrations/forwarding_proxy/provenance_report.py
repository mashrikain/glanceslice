"""Retrospectively classify heartbeat rows using a local export and journal.

The report never rewrites rows or infers authorship. A journal match establishes
that a payload was queued and marked uploaded by workspace-sync.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3


def epoch(value):
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    return float(value)


def fingerprint(row):
    return (int(epoch(row.get("time"))), row.get("entity"), row.get("project"),
            row.get("category"), row.get("is_write"), row.get("lines"),
            row.get("human_line_changes"))


def load_journal(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return [json.loads(row[0]) for row in db.execute(
            "SELECT payload FROM playback_outbox WHERE uploaded_at IS NOT NULL ORDER BY id")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--journal", type=Path, required=True)
    args = parser.parse_args()
    rows = json.loads(args.export.read_text(encoding="utf-8-sig"))["heartbeats"]
    journal = load_journal(args.journal)
    available = defaultdict(list)
    for index, row in enumerate(rows):
        available[fingerprint(row)].append(index)
    matched = {}
    for event in journal:
        candidates = available[fingerprint(event)]
        if candidates:
            matched[candidates.pop(0)] = event
    native = [i for i, r in enumerate(rows) if "vscode-hackatime/" in str(r.get("user_agent", "")).lower()]
    sync = [i for i, r in enumerate(rows) if "workspace-sync" in str(r.get("user_agent", "")).lower()]
    print(json.dumps({
        "export_rows": len(rows),
        "journal_uploaded_rows": len(journal),
        "journal_exact_matches": len(matched),
        "journal_match_rate": len(matched) / len(journal) if journal else None,
        "native_label_candidates": len(native),
        "sync_label_rows": len(sync),
        "sync_rows_with_journal_match": sum(i in matched for i in sync),
        "sync_rows_without_journal_match": sum(i not in matched for i in sync),
        "journal_payload_user_agents": Counter(str(e.get("user_agent")) for e in journal),
        "journal_payloads_without_cursor_fields": sum("lineno" not in e and "cursorpos" not in e for e in journal),
        "interpretation": {
            "journal_match": "queued and marked uploaded by workspace-sync",
            "native_label_candidate": "claimed vscode-hackatime label with no journal match",
            "authorship": "not established by this report",
        },
    }, indent=2))


if __name__ == "__main__":
    main()
