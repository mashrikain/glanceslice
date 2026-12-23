"""Run the relay in explicit legacy-label compatibility mode."""
from __future__ import annotations

import os

from glanceslice.forwarding_proxy.server import run


def main() -> None:
    os.environ["REQUIRE_NATIVE_HEARTBEAT"] = "0"
    run()


if __name__ == "__main__":
    main()
