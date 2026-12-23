"""Verify the local audit chain against an optional retained tail digest."""

import argparse
import hashlib
import json
from pathlib import Path

GENESIS = "0" * 64


def record_digest(event: dict) -> str:
    canonical = json.dumps(event, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify(path: Path) -> tuple[int, str]:
    count, previous = 0, GENESIS
    with path.open(encoding="utf-8") as log:
        for count, line in enumerate(log, start=1):
            try:
                event = json.loads(line)
                if not isinstance(event, dict) or not line.endswith("\n"):
                    raise ValueError("expected one complete JSON object")
                supplied = event.pop("record_sha256", None)
                if event.get("previous_record_sha256") != previous:
                    raise ValueError("previous digest mismatch")
                previous = record_digest(event)
                if supplied != previous:
                    raise ValueError("record digest mismatch")
            except ValueError as exc:
                raise ValueError(f"line {count}: {exc}") from exc
    return count, previous


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--expected-tail")
    args = parser.parse_args()
    try:
        count, tail = verify(args.path)
        if args.expected_tail is not None and tail != args.expected_tail:
            raise ValueError("log tail differs from the retained digest")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Audit verification failed: {exc}\n")
    print(f"records={count} tail_sha256={tail}")


if __name__ == "__main__":
    main()
