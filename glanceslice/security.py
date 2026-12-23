"""Workspace containment & path-safety guards for GlanceSlice v3.

Prevents path traversal (`../../`), drive-letter escapes, symlink/junction
escapes outside `workspace_root`, and unsafe snapshot IDs in local Studio HTTP.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")


class PathSecurityError(ValueError):
    """Raised when a path escapes its permitted root directory."""


def validate_safe_id(value: str, label: str = "id") -> str:
    s = str(value or "").strip()
    if not _SAFE_ID_RE.match(s) or ".." in s:
        raise PathSecurityError(f"Invalid {label}: `{value}`")
    return s


def is_within_root(target: Path, root: Path) -> bool:
    """True iff resolved `target` resides strictly inside or equal to resolved `root`."""
    try:
        t_res = target.resolve(strict=False)
        r_res = root.resolve(strict=False)
        # On Windows compare case-insensitively via os.path.commonpath
        common = os.path.commonpath([str(t_res), str(r_res)])
        return os.path.normcase(common) == os.path.normcase(str(r_res))
    except Exception:
        return False


def safe_resolve_under_root(
    root: str | Path,
    candidate: str | Path,
    *,
    allow_outside: bool = False,
) -> tuple[str, Path]:
    """Resolve `candidate` under `root`, rejecting symlink/traversal escapes by default."""
    root_p = Path(root).resolve()
    cand_p = Path(candidate)
    if not cand_p.is_absolute():
        joined = root_p / cand_p
    else:
        joined = cand_p
    resolved = joined.resolve(strict=False)

    if not allow_outside and not is_within_root(resolved, root_p):
        raise PathSecurityError(
            f"Path `{candidate}` escapes workspace root `{root_p}`."
        )
    try:
        rel = resolved.relative_to(root_p).as_posix()
    except ValueError:
        rel = resolved.name
    return rel, resolved
