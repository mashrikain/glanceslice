"""Plane C: Content-addressed lossless anchor store & fail-closed expansion.

Every file, AST symbol, citation, and history block receives a short citable ID
(S01, F01, H01) mapped to a cryptographic content-addressed anchor record.
Expanding an anchor verifies live disk SHA-256 hashes and warns immediately on
staleness instead of returning outdated code silently.
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
from typing import Any

from .analyzer import sha256_text, slice_lines_with_bytes
from .schema import AnchorRecord


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class AnchorStore:
    def __init__(self, store_root: str | Path) -> None:
        self.root = Path(store_root).resolve()
        self.blobs_dir = self.root / "blobs"
        self.snapshots_dir = self.root / "snapshots"
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)

    def put_blob(self, text: str) -> str:
        digest = sha256_text(text)
        blob_path = self.blobs_dir / f"{digest}.txt"
        if not blob_path.exists():
            _atomic_write_text(blob_path, text)
        return digest

    def get_blob(self, digest: str) -> str | None:
        blob_path = self.blobs_dir / f"{digest}.txt"
        if not blob_path.exists():
            return None
        return blob_path.read_text(encoding="utf-8", errors="replace")

    def snapshot_dir(self, snapshot_id: str) -> Path:
        d = self.snapshots_dir / snapshot_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def save_snapshot(self, snapshot_id: str, manifest: dict[str, Any]) -> Path:
        path = self.snapshot_dir(snapshot_id) / "manifest.json"
        _atomic_write_text(path, json.dumps(manifest, indent=2, ensure_ascii=False))
        return path

    def load_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        path = self.snapshots_dir / snapshot_id / "manifest.json"
        if not path.exists():
            raise FileNotFoundError(f"Snapshot `{snapshot_id}` not found in {self.snapshots_dir}")
        return json.loads(path.read_text(encoding="utf-8"))

    def list_snapshots(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.snapshots_dir.exists():
            return out
        for d in sorted(self.snapshots_dir.iterdir()):
            m = d / "manifest.json"
            if m.exists():
                try:
                    data = json.loads(m.read_text(encoding="utf-8"))
                    out.append(
                        {
                            "snapshot_id": data.get("snapshot_id", d.name),
                            "generation": data.get("generation", 1),
                            "parent_snapshot_id": data.get("parent_snapshot_id"),
                            "objective": data.get("control_plane", {}).get("objective", ""),
                            "created_at": data.get("created_at", ""),
                        }
                    )
                except Exception:
                    continue
        return out

    def expand(
        self,
        snapshot_id: str,
        query: str,
        start_line: int | None = None,
        end_line: int | None = None,
        check_live_disk: bool = True,
    ) -> dict[str, Any]:
        """Resolve an anchor/symbol/file:range deterministically (fail-closed on ambiguity)."""
        manifest = self.load_snapshot(snapshot_id)
        anchors = [AnchorRecord(**a) for a in manifest.get("anchors", [])]
        workspace_root = Path(manifest["workspace_root"])

        # Direct path:start-end notation (e.g. "glanceslice/tokens.py:10-45")
        if ":" in query and not query.startswith(("code:", "hist:", "file:")):
            left, right = query.rsplit(":", 1)
            if "-" in right:
                parts = right.replace("L", "").split("-", 1)
                if parts[0].isdigit() and parts[1].isdigit():
                    query = left
                    start_line = int(parts[0])
                    end_line = int(parts[1])

        # Stage 1: Exact short_id or exact anchor_id
        q_strip = query.strip()
        exact = [a for a in anchors if a.short_id.upper() == q_strip.upper() or a.anchor_id == q_strip]
        if len(exact) == 1:
            return self._materialize_anchor(exact[0], manifest, workspace_root, start_line, end_line, check_live_disk)

        # Stage 2: Exact path match (for file slice)
        norm_q = q_strip.replace("\\", "/")
        file_exact = [a for a in anchors if a.kind == "file" and (a.path == norm_q or a.path.endswith("/" + norm_q))]
        if len(file_exact) == 1:
            return self._materialize_anchor(file_exact[0], manifest, workspace_root, start_line, end_line, check_live_disk)

        # Stage 3: Qualified name or short symbol name match
        sym_exact = [
            a for a in anchors
            if a.qualified_name == q_strip
            or a.qualified_name.endswith("." + q_strip)
            or f"{a.path}:{a.qualified_name}" == norm_q
        ]
        if len(sym_exact) == 1:
            return self._materialize_anchor(sym_exact[0], manifest, workspace_root, start_line, end_line, check_live_disk)
        if len(sym_exact) > 1:
            return {
                "status": "ambiguous",
                "query": query,
                "message": "Multiple anchors matched; re-call expand with an exact short_id.",
                "candidates": [
                    {
                        "short_id": a.short_id,
                        "path": a.path,
                        "qualified_name": a.qualified_name,
                        "lines": f"{a.line_start}-{a.line_end}",
                    }
                    for a in sym_exact[:15]
                ],
            }

        # Stage 4: Substring suggestion (fail-closed — never silently pick a fuzzy guess!)
        q_low = q_strip.lower()
        near = [
            a for a in anchors
            if q_low in a.qualified_name.lower() or q_low in a.path.lower() or q_low in a.signature.lower()
        ]
        return {
            "status": "not_found",
            "query": query,
            "message": "No unique exact anchor matched. Refusing silent fuzzy guess.",
            "suggestions": [
                {
                    "short_id": a.short_id,
                    "path": a.path,
                    "qualified_name": a.qualified_name,
                    "lines": f"{a.line_start}-{a.line_end}",
                }
                for a in near[:12]
            ],
        }

    def _materialize_anchor(
        self,
        anchor: AnchorRecord,
        manifest: dict[str, Any],
        workspace_root: Path,
        override_start: int | None,
        override_end: int | None,
        check_live_disk: bool,
    ) -> dict[str, Any]:
        blob = self.get_blob(anchor.file_sha256)
        if blob is None:
            return {
                "status": "error",
                "short_id": anchor.short_id,
                "message": f"Missing lossless blob {anchor.file_sha256[:12]}",
            }

        s_line = override_start if override_start is not None else anchor.line_start
        e_line = override_end if override_end is not None else anchor.line_end
        snapshot_text, _, _ = slice_lines_with_bytes(blob, s_line, e_line)

        result: dict[str, Any] = {
            "status": "ok",
            "snapshot_id": manifest["snapshot_id"],
            "short_id": anchor.short_id,
            "anchor_id": anchor.anchor_id,
            "kind": anchor.kind,
            "path": anchor.path,
            "qualified_name": anchor.qualified_name,
            "line_start": s_line,
            "line_end": e_line,
            "stale": False,
            "content": snapshot_text,
        }

        if not check_live_disk or anchor.kind == "history":
            return result

        live_path = workspace_root / anchor.path
        if not live_path.exists():
            result["stale"] = True
            result["staleness_note"] = "File no longer exists on disk; returning immutable snapshot text."
            return result

        live_raw = live_path.read_text(encoding="utf-8", errors="replace")
        live_sha = sha256_text(live_raw)
        if live_sha != anchor.file_sha256:
            result["stale"] = True
            result["snapshot_content"] = snapshot_text
            # Attempt AST symbol relocation if Python symbol
            relocated = _relocate_python_symbol(live_raw, anchor.qualified_name) if anchor.path.endswith(".py") and anchor.kind == "symbol" else None
            if relocated:
                ns, ne = relocated
                fresh_text, _, _ = slice_lines_with_bytes(live_raw, ns, ne)
                result["line_start"] = ns
                result["line_end"] = ne
                result["content"] = fresh_text
                result["staleness_note"] = (
                    f"File changed on disk since snapshot ({anchor.file_sha256[:8]} -> {live_sha[:8]}). "
                    f"Relocated `{anchor.qualified_name}` via AST to lines {ns}-{ne}."
                )
            else:
                fresh_text, _, _ = slice_lines_with_bytes(live_raw, s_line, e_line)
                result["content"] = fresh_text
                result["staleness_note"] = (
                    f"File changed on disk since snapshot ({anchor.file_sha256[:8]} -> {live_sha[:8]}). "
                    "Returning live disk lines (snapshot_content preserved separately)."
                )
        return result


def _relocate_python_symbol(source: str, qualified_name: str) -> tuple[int, int] | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    parts = qualified_name.split(".")
    for node in tree.body:
        if len(parts) == 1 and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == parts[0]:
            return node.lineno, getattr(node, "end_lineno", node.lineno) or node.lineno
        if len(parts) == 2 and isinstance(node, ast.ClassDef) and node.name == parts[0]:
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == parts[1]:
                    return item.lineno, getattr(item, "end_lineno", item.lineno) or item.lineno
    return None
