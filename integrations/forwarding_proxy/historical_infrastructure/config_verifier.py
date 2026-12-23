from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit


def check(config: dict) -> list[str]:
    errors = []
    listener = config.get("listener", {})
    if listener.get("host") != "127.0.0.1":
        errors.append("listener must be loopback")
    if not isinstance(listener.get("port"), int) or not 1 <= listener["port"] <= 65535:
        errors.append("listener port is invalid")
    if config.get("body_policy") != "preserve_bytes":
        errors.append("body policy must preserve bytes")
    if config.get("user_agent_policy") != "preserve_incoming":
        errors.append("user-agent policy must preserve incoming attribution")
    if config.get("heartbeat_mode") not in {"native", "legacy_compatibility"}:
        errors.append("heartbeat mode is missing")
    for key in ("native_client_target", "heartbeat_upstream", "sync_target", "sync_upstream"):
        parsed = urlsplit(str(config.get(key, "")))
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            errors.append(f"{key} is not an HTTP URL")
        if parsed.username or parsed.password or parsed.fragment:
            errors.append(f"{key} contains prohibited URL material")
    if config.get("native_client_target") == config.get("heartbeat_upstream"):
        errors.append("native client and heartbeat upstream must be distinct")
    if config.get("sync_target") == config.get("sync_upstream"):
        errors.append("sync client and sync upstream must be distinct")
    return errors


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) == 2 else Path("endpoint-config.example.json")
    errors = check(json.loads(path.read_text(encoding="utf-8")))
    if errors:
        print("INVALID\n" + "\n".join(errors))
        return 1
    print("VALIDATED_RECONSTRUCTION_CONFIG")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
