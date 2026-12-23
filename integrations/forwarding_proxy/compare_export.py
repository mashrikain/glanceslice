"""Summarize a local Hackatime export and optionally match a playback journal."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from statistics import median


def seconds(value):
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    return value


def key(row):
    fields = ("entity", "project", "category", "is_write", "lines", "human_line_changes")
    return (int(seconds(row["time"])), *(row.get(field) for field in fields))


def summary(rows):
    def gaps(field):
        stamps = sorted(seconds(r[field]) for r in rows)
        return [b - a for a, b in zip(stamps, stamps[1:])]

    events = gaps("time")
    created = gaps("created_at")
    return dict(rows=len(rows), event_gaps_60s=events.count(60),
                created_gaps_60s=created.count(60), same_creation_second=created.count(0),
                median_creation_delay_s=median(seconds(r["created_at"]) - seconds(r["time"]) for r in rows),
                cursor_pairs=sum(r.get("cursorpos") is not None and r.get("lineno") is not None for r in rows),
                writes=sum(r.get("is_write") is True for r in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--journal", type=Path)
    args = parser.parse_args()
    rows = json.loads(args.export.read_text(encoding="utf-8-sig"))["heartbeats"]
    report = {"rows": len(rows), "distinct_ids": len({r["id"] for r in rows}),
              "projects": Counter(r["project"] for r in rows), "labels": {}}
    for label in sorted({r["user_agent"] for r in rows}):
        report["labels"][label] = summary([r for r in rows if r["user_agent"] == label])
    if args.journal:
        with closing(sqlite3.connect(args.journal.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            events = [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM playback_outbox WHERE uploaded_at IS NOT NULL")]
        keys = Counter(key(r) for r in events)
        report["journal"] = dict(uploaded=len(events), distinct_keys=len(keys),
            matched=(keys & Counter(map(key, rows))).total(),
            matched_including_agent=(Counter((key(r), r.get("user_agent")) for r in events)
                                      & Counter((key(r), r["user_agent"]) for r in rows)).total(),
            cursor_keys_absent=sum("lineno" not in e and "cursorpos" not in e for e in events))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
