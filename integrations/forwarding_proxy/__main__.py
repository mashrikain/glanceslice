import argparse
import json
from pathlib import Path

from .server import run
from .sessions import compact_session


def main() -> None:
    parser = argparse.ArgumentParser(description="GlanceSlice session bridge")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="start the loopback HTTP service")
    compact = commands.add_parser("compact", help="compact one session envelope locally")
    compact.add_argument("session", type=Path)
    compact.add_argument("--workspace", type=Path, required=True)
    compact.add_argument("--store", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "compact":
        payload = json.loads(args.session.read_text(encoding="utf-8-sig"))
        print(json.dumps(compact_session(payload, args.workspace, args.store), indent=2))
    else:
        run()

if __name__ == "__main__":
    main()
