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
import re
from pathlib import Path
from typing import Any

from .analyzer import sha256_text, slice_lines_with_bytes
from .schema import AnchorRecord, CitationSpec
from .secret_guard import redact_secrets

_INLINE_CITE_RE = re.compile(
    r"\[\[CITE:([^\[\]:]+):(\d+)-(\d+)(?:\|([^\[\]]*))?\]\]"
)


def parse_inline_citations(text: str) -> list[CitationSpec]:
    """Extract explicit [[CITE:path:start-end|reason]] markers from single-call LLM compaction text."""
    out: list[CitationSpec] = []
    seen: set[tuple[str, int, int]] = set()
    for m in _INLINE_CITE_RE.finditer(text or ""):
        path = m.group(1).strip()
        s = max(1, int(m.group(2)))
        e = max(s, int(m.group(3)))
        reason = (m.group(4) or "Inline single-call citation").strip()
        key = (path, s, e)
        if key not in seen:
            seen.add(key)
            out.append(CitationSpec(path=path, start_line=s, end_line=e, reason=reason))
    return out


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

    def gc(self, *, keep_latest: int = 10, max_store_mb: float = 250.0) -> dict[str, Any]:
        """Garbage-collect old snapshots and unreferenced content-addressed blobs."""
        import shutil

        snaps_meta: list[tuple[str, str, Path]] = []
        if self.snapshots_dir.exists():
            for d in self.snapshots_dir.iterdir():
                m = d / "manifest.json"
                if m.exists():
                    try:
                        data = json.loads(m.read_text(encoding="utf-8"))
                        snaps_meta.append((str(data.get("created_at", "")), d.name, d))
                    except Exception:
                        snaps_meta.append(("", d.name, d))
        snaps_meta.sort(key=lambda t: (t[0], t[1]))

        removed_snaps: list[str] = []
        while len(snaps_meta) > max(1, keep_latest):
            _, sid, sdir = snaps_meta.pop(0)
            shutil.rmtree(sdir, ignore_errors=True)
            removed_snaps.append(sid)

        # Also prune oldest if total store size exceeds max_store_mb
        def _dir_bytes(path: Path) -> int:
            return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) if path.exists() else 0

        max_bytes = int(max_store_mb * 1024 * 1024)
        while len(snaps_meta) > 1 and _dir_bytes(self.root) > max_bytes:
            _, sid, sdir = snaps_meta.pop(0)
            shutil.rmtree(sdir, ignore_errors=True)
            removed_snaps.append(sid)

        # Collect all still-referenced blob digests
        referenced: set[str] = set()
        for _, _, sdir in snaps_meta:
            m = sdir / "manifest.json"
            if not m.exists():
                continue
            try:
                data = json.loads(m.read_text(encoding="utf-8"))
                for a in data.get("anchors", []):
                    if a.get("file_sha256"):
                        referenced.add(a["file_sha256"])
                for h in data.get("history_records", []):
                    if h.get("blob_sha256"):
                        referenced.add(h["blob_sha256"])
                for mod in data.get("modules", []):
                    if mod.get("file_sha256"):
                        referenced.add(mod["file_sha256"])
            except Exception:
                continue

        removed_blobs = 0
        if self.blobs_dir.exists():
            for bf in list(self.blobs_dir.glob("*.txt")):
                digest = bf.stem
                if digest not in referenced:
                    try:
                        bf.unlink()
                        removed_blobs += 1
                    except OSError:
                        continue

        return {
            "kept_snapshots": len(snaps_meta),
            "removed_snapshots": removed_snaps,
            "removed_orphan_blobs": removed_blobs,
            "store_size_mb": round(_dir_bytes(self.root) / (1024 * 1024), 2),
        }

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

    def search(
        self,
        snapshot_id: str,
        query: str,
        kind: str | None = None,
        path_filter: str | None = None,
        limit: int = 15,
    ) -> dict[str, Any]:
        """Fast deterministic search across all Plane C anchors (symbols, files, history)."""
        manifest = self.load_snapshot(snapshot_id)
        anchors = [AnchorRecord(**a) for a in manifest.get("anchors", [])]
        terms = [t.lower() for t in re.findall(r"[A-Za-z0-9_./:-]+", query) if len(t) >= 2]
        if not terms:
            terms = [query.strip().lower()]

        scored: list[tuple[int, AnchorRecord]] = []
        for a in anchors:
            if kind and a.kind != kind:
                continue
            if path_filter and path_filter.lower() not in a.path.lower():
                continue
            hay_name = a.qualified_name.lower()
            hay_sig = a.signature.lower()
            hay_path = a.path.lower()
            score = 0
            for t in terms:
                if t == hay_name or hay_name.endswith("." + t):
                    score += 10
                elif t in hay_name:
                    score += 6
                if t in hay_sig:
                    score += 3
                if t in hay_path:
                    score += 2
            if score > 0:
                scored.append((score, a))

        scored.sort(key=lambda pair: (-pair[0], pair[1].path, pair[1].line_start))
        hits = [
            {
                "short_id": a.short_id,
                "kind": a.kind,
                "path": a.path,
                "qualified_name": a.qualified_name,
                "lines": f"{a.line_start}-{a.line_end}",
                "signature": a.signature,
                "priority": a.priority,
                "text_tokens": a.text_tokens,
                "score": sc,
            }
            for sc, a in scored[: max(1, limit)]
        ]

        # Content grep fallback across lossless Plane C blobs (e.g. searching "req_0100" inside H01 logs!)
        content_hits: list[dict[str, Any]] = []
        if len(hits) < 3 and len(query.strip()) >= 3:
            needle = query.strip().lower()
            seen_blobs: set[str] = set()
            for a in anchors:
                if a.kind not in {"file", "history"}:
                    continue
                if kind and a.kind != kind:
                    continue
                if path_filter and path_filter.lower() not in a.path.lower():
                    continue
                if a.file_sha256 in seen_blobs:
                    continue
                seen_blobs.add(a.file_sha256)
                blob = self.get_blob(a.file_sha256)
                if not blob:
                    continue
                for ln_no, ln_txt in enumerate(blob.splitlines(), start=1):
                    if needle in ln_txt.lower():
                        content_hits.append(
                            {
                                "short_id": f"{a.short_id}:{max(1, ln_no - 2)}-{ln_no + 2}",
                                "parent_id": a.short_id,
                                "kind": f"{a.kind}_line_match",
                                "path": a.path,
                                "line": ln_no,
                                "preview": ln_txt.strip()[:140],
                            }
                        )
                        if len(content_hits) >= limit:
                            break
                if len(content_hits) >= limit:
                    break

        return {
            "snapshot_id": snapshot_id,
            "query": query,
            "total_matches": len(scored),
            "hits": hits,
            "content_matches": content_hits,
        }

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

        live_raw = redact_secrets(live_path.read_text(encoding="utf-8", errors="replace"), enabled=True).text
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
