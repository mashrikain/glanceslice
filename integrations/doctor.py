"""Environment & readiness diagnostic (`glanceslice doctor`)."""

from __future__ import annotations

import platform
import shutil
import sys
from pathlib import Path
from typing import Any

from .glyphs import GlyphSafeFontChain


def run_doctor(store_root: str | Path) -> dict[str, Any]:
    checks: dict[str, Any] = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "git_available": shutil.which("git") is not None,
    }
    deps: dict[str, bool] = {}
    for mod in ("PIL", "pygments", "tiktoken", "fontTools"):
        try:
            __import__(mod)
            deps[mod] = True
        except Exception:
            deps[mod] = False
    checks["dependencies"] = deps

    # Verify font discovery + zero-tofu Unicode coverage
    probe_text = "abc 0123 → ← ↑ ↓ ≥ ≤ ≠ … — “hi” café Zürich বাংলা 日本語 한국어 🔥"
    try:
        fc = GlyphSafeFontChain("arial_narrow", 9)
        audit = fc.audit_text(probe_text)
        checks["font_chain"] = {
            "primary": audit["primary_font"],
            "fallback_count": len(fc.chain) - 1,
            "unmapped_tofu_count": audit["unmapped_tofu_count"],
        }
    except Exception as exc:
        checks["font_chain"] = {"error": str(exc)}

    store_p = Path(store_root).resolve()
    snap_count = 0
    size_bytes = 0
    if store_p.exists():
        snaps = store_p / "snapshots"
        if snaps.exists():
            snap_count = sum(1 for d in snaps.iterdir() if (d / "manifest.json").exists())
        size_bytes = sum(f.stat().st_size for f in store_p.rglob("*") if f.is_file())
    checks["store"] = {
        "path": str(store_p),
        "snapshots": snap_count,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
    }

    checks["ok"] = all(deps.values()) and checks["font_chain"].get("unmapped_tofu_count", 1) == 0
    return checks
