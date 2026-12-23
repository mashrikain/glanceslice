"""Multi-language static code analyzer and dependency/call graph builder.

Extracts classes, methods, functions, constants, signatures, docstrings,
exact line/byte ranges, imports, calls, and inheritance edges with zero LLM calls.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import os
import re
from pathlib import Path
from typing import Iterable

from .tokens import count_text_tokens

SUPPORTED_CODE_EXTS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".c", ".h", ".cpp", ".hpp",
    ".md", ".json", ".toml", ".yaml", ".yml", ".txt", ".sh", ".ps1", ".html", ".css",
}

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".pytest_cache",
    ".ruff_cache", ".mypy_cache", ".venv", "venv", "dist", "build", ".next",
    "runs", "artifacts", "backups",
}


@dataclasses.dataclass
class SymbolInfo:
    path: str                  # workspace-relative POSIX path
    qualified_name: str        # e.g. Router.select_key or build_map
    short_name: str            # e.g. select_key
    kind: str                  # "class", "method", "function", "constant", "section"
    signature: str
    line_start: int
    line_end: int
    byte_start: int
    byte_end: int
    span_sha256: str
    text_tokens: int
    docstring: str = ""
    calls: list[str] = dataclasses.field(default_factory=list)
    bases: list[str] = dataclasses.field(default_factory=list)
    complexity: int = 1


@dataclasses.dataclass
class ModuleInfo:
    rel_path: str
    abs_path: str
    language: str
    file_sha256: str
    line_count: int
    char_count: int
    text_tokens: int
    raw_text: str
    imports: list[str] = dataclasses.field(default_factory=list)
    symbols: list[SymbolInfo] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class GraphEdge:
    source: str       # rel_path
    target: str       # rel_path
    kind: str         # "import", "call", "inherit"
    label: str = ""   # symbol name or import stem
    weight: float = 1.0


@dataclasses.dataclass
class CodebaseGraph:
    workspace_root: str
    modules: dict[str, ModuleInfo]
    edges: list[GraphEdge]

    def neighbors(self, rel_path: str) -> tuple[list[GraphEdge], list[GraphEdge]]:
        outgoing = [e for e in self.edges if e.source == rel_path]
        incoming = [e for e in self.edges if e.target == rel_path]
        return outgoing, incoming


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _line_byte_offsets(text: str) -> list[int]:
    """Return 0-based UTF-8 byte offset of the start of each 1-based line."""
    raw = text.encode("utf-8")
    offsets = [0]
    idx = 0
    while True:
        pos = raw.find(b"\n", idx)
        if pos == -1:
            break
        offsets.append(pos + 1)
        idx = pos + 1
    offsets.append(len(raw))
    return offsets


def slice_lines_with_bytes(text: str, start_line: int, end_line: int) -> tuple[str, int, int]:
    lines = text.splitlines(keepends=True)
    if not lines:
        return "", 0, 0
    s = max(1, min(start_line, len(lines)))
    e = max(s, min(end_line, len(lines)))
    offsets = _line_byte_offsets(text)
    byte_start = offsets[s - 1] if s - 1 < len(offsets) else 0
    byte_end = offsets[e] if e < len(offsets) else offsets[-1]
    snippet = "".join(lines[s - 1 : e])
    return snippet, byte_start, byte_end


def _detect_language(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".py":
        return "python"
    if ext in {".ts", ".tsx"}:
        return "typescript"
    if ext in {".js", ".jsx", ".mjs", ".cjs"}:
        return "javascript"
    if ext == ".go":
        return "go"
    if ext == ".rs":
        return "rust"
    if ext in {".c", ".h", ".cpp", ".hpp"}:
        return "c"
    if ext == ".java":
        return "java"
    if ext == ".md":
        return "markdown"
    if ext == ".json":
        return "json"
    if ext == ".html":
        return "html"
    if ext == ".css":
        return "css"
    return "text"


def _unparse_safe(node: ast.AST | None) -> str:
    if node is None:
        return ""
    try:
        return ast.unparse(node)
    except Exception:
        return ""


def _py_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    args_str = _unparse_safe(node.args)
    ret_str = f" -> {_unparse_safe(node.returns)}" if node.returns else ""
    sig = f"{prefix}{node.name}({args_str}){ret_str}"
    return sig[:140] + ("..." if len(sig) > 140 else "")


def _py_calls(node: ast.AST) -> list[str]:
    calls: list[str] = []
    seen: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            fn = sub.func
            name = ""
            if isinstance(fn, ast.Name):
                name = fn.id
            elif isinstance(fn, ast.Attribute):
                name = fn.attr
            if name and name not in seen and not name.startswith("__"):
                seen.add(name)
                calls.append(name)
    return calls


def _py_complexity(node: ast.AST) -> int:
    score = 1
    for sub in ast.walk(node):
        if isinstance(sub, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith, ast.BoolOp, ast.IfExp)):
            score += 1
    return score


def _analyze_python(rel_path: str, text: str) -> tuple[list[str], list[SymbolInfo]]:
    imports: list[str] = []
    symbols: list[SymbolInfo] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return imports, _analyze_generic_blocks(rel_path, text)

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = ("." * node.level) + (node.module or "")
            if mod:
                imports.append(mod)
            for alias in node.names:
                if node.module:
                    imports.append(f"{mod}.{alias.name}")
                else:
                    imports.append(f"{mod}{alias.name}")

    def _add_symbol(
        qname: str,
        sname: str,
        kind: str,
        sig: str,
        lineno: int,
        end_lineno: int,
        doc: str = "",
        calls: list[str] | None = None,
        bases: list[str] | None = None,
        complexity: int = 1,
    ) -> None:
        snippet, b_start, b_end = slice_lines_with_bytes(text, lineno, end_lineno)
        symbols.append(
            SymbolInfo(
                path=rel_path,
                qualified_name=qname,
                short_name=sname,
                kind=kind,
                signature=sig,
                line_start=lineno,
                line_end=end_lineno,
                byte_start=b_start,
                byte_end=b_end,
                span_sha256=sha256_text(snippet),
                text_tokens=count_text_tokens(snippet),
                docstring=(doc.splitlines()[0].strip()[:120] if doc else ""),
                calls=calls or [],
                bases=bases or [],
                complexity=complexity,
            )
        )

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
            _add_symbol(
                qname=node.name,
                sname=node.name,
                kind="function",
                sig=_py_signature(node),
                lineno=node.lineno,
                end_lineno=end_ln,
                doc=ast.get_docstring(node) or "",
                calls=_py_calls(node),
                complexity=_py_complexity(node),
            )
        elif isinstance(node, ast.ClassDef):
            end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
            bases = [_unparse_safe(b) for b in node.bases if _unparse_safe(b)]
            base_sig = f"({', '.join(bases)})" if bases else ""
            _add_symbol(
                qname=node.name,
                sname=node.name,
                kind="class",
                sig=f"class {node.name}{base_sig}",
                lineno=node.lineno,
                end_lineno=end_ln,
                doc=ast.get_docstring(node) or "",
                calls=_py_calls(node),
                bases=bases,
                complexity=_py_complexity(node),
            )
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    m_end = getattr(item, "end_lineno", item.lineno) or item.lineno
                    _add_symbol(
                        qname=f"{node.name}.{item.name}",
                        sname=item.name,
                        kind="method",
                        sig=_py_signature(item),
                        lineno=item.lineno,
                        end_lineno=m_end,
                        doc=ast.get_docstring(item) or "",
                        calls=_py_calls(item),
                        complexity=_py_complexity(item),
                    )
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets: list[str] = []
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id.isupper() and len(t.id) >= 2:
                        targets.append(t.id)
            elif isinstance(node.target, ast.Name) and node.target.id.isupper() and len(node.target.id) >= 2:
                targets.append(node.target.id)
            end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
            for tname in targets:
                snippet, _, _ = slice_lines_with_bytes(text, node.lineno, min(end_ln, node.lineno + 1))
                first_line = snippet.splitlines()[0].strip()[:120] if snippet else tname
                _add_symbol(
                    qname=tname,
                    sname=tname,
                    kind="constant",
                    sig=first_line,
                    lineno=node.lineno,
                    end_lineno=end_ln,
                )

    return imports, symbols


_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+.*?\s+from\s+['"]([^'"]+)['"]|require\(\s*['"]([^'"]+)['"]\s*\))"""
)
_JS_DEF_RE = re.compile(
    r"""^\s*(?:export\s+(?:default\s+)?)?(?:(async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)|class\s+([A-Za-z_$][\w$]*)(?:\s+extends\s+([A-Za-z_$][\w$.]*))?|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?\(([^)]*)\)\s*=>)"""
)
_JS_CALL_RE = re.compile(r"""\b([A-Za-z_$][\w$]{2,})\s*\(""")
_JS_KEYWORDS = {"if", "for", "while", "switch", "catch", "function", "return", "typeof", "import", "new", "super"}


def _analyze_js_ts(rel_path: str, text: str) -> tuple[list[str], list[SymbolInfo]]:
    imports: list[str] = []
    for m in _JS_IMPORT_RE.finditer(text):
        imp = m.group(1) or m.group(2)
        if imp:
            imports.append(imp)

    lines = text.splitlines()
    symbols: list[SymbolInfo] = []
    n = len(lines)
    i = 0
    while i < n:
        m = _JS_DEF_RE.match(lines[i])
        if not m:
            i += 1
            continue
        start_ln = i + 1
        if m.group(2):
            kind = "function"
            name = m.group(2)
            sig = f"{'async ' if m.group(1) else ''}function {name}({m.group(3).strip()})"
            bases: list[str] = []
        elif m.group(4):
            kind = "class"
            name = m.group(4)
            bases = [m.group(5)] if m.group(5) else []
            sig = f"class {name}" + (f" extends {m.group(5)}" if m.group(5) else "")
        else:
            kind = "function"
            name = m.group(6)
            sig = f"const {name} = ({m.group(7).strip()}) =>"
            bases = []

        # Brace-match block end
        depth = 0
        seen_open = False
        end_ln = start_ln
        for j in range(i, min(n, i + 400)):
            ln = lines[j]
            depth += ln.count("{") - ln.count("}")
            if "{" in ln:
                seen_open = True
            end_ln = j + 1
            if seen_open and depth <= 0:
                break
        snippet, b_start, b_end = slice_lines_with_bytes(text, start_ln, end_ln)
        calls = [c for c in dict.fromkeys(_JS_CALL_RE.findall(snippet)) if c != name and c not in _JS_KEYWORDS][:25]
        symbols.append(
            SymbolInfo(
                path=rel_path,
                qualified_name=name,
                short_name=name,
                kind=kind,
                signature=sig[:140],
                line_start=start_ln,
                line_end=end_ln,
                byte_start=b_start,
                byte_end=b_end,
                span_sha256=sha256_text(snippet),
                text_tokens=count_text_tokens(snippet),
                calls=calls,
                bases=bases,
                complexity=max(1, snippet.count("if ") + snippet.count("for ") + snippet.count("catch") + 1),
            )
        )
        i = max(i + 1, end_ln)
    return imports, symbols


_GO_DEF_RE = re.compile(r"^\s*(?:func\s+(?:\([^)]+\)\s+)?([A-Za-z_]\w*)\s*\(([^)]*)\)|type\s+([A-Za-z_]\w*)\s+(struct|interface)\b)")
_RUST_DEF_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn\s+([A-Za-z_]\w*)\s*(?:<[^>]*>)?\(([^)]*)\)|struct\s+([A-Za-z_]\w*)|enum\s+([A-Za-z_]\w*)|trait\s+([A-Za-z_]\w*)|impl(?:<[^>]*>)?\s+([A-Za-z_][\w:<>]*))")


def _analyze_go_rust(rel_path: str, text: str, lang: str) -> tuple[list[str], list[SymbolInfo]]:
    imports: list[str] = []
    symbols: list[SymbolInfo] = []
    lines = text.splitlines()
    n = len(lines)
    pat = _GO_DEF_RE if lang == "go" else _RUST_DEF_RE
    for i, ln in enumerate(lines):
        if lang == "go" and ln.strip().startswith("import "):
            for qm in re.findall(r'"([^"]+)"', ln):
                imports.append(qm)
        elif lang == "rust" and ln.strip().startswith("use "):
            um = re.match(r"^\s*use\s+([^;]+);", ln)
            if um:
                imports.append(um.group(1).strip())
        m = pat.match(ln)
        if not m:
            continue
        start_ln = i + 1
        if lang == "go":
            if m.group(1):
                kind, name, sig = "function", m.group(1), ln.strip()[:120]
            else:
                kind, name, sig = "class", m.group(3), ln.strip()[:120]
        else:
            name = next((g for g in m.groups() if g), f"sym_{start_ln}")
            kind = "function" if m.group(1) else "class"
            sig = ln.strip()[:120]
        depth = 0
        seen_open = False
        end_ln = start_ln
        for j in range(i, min(n, i + 300)):
            depth += lines[j].count("{") - lines[j].count("}")
            if "{" in lines[j]:
                seen_open = True
            end_ln = j + 1
            if seen_open and depth <= 0:
                break
        snippet, b_start, b_end = slice_lines_with_bytes(text, start_ln, end_ln)
        symbols.append(
            SymbolInfo(
                path=rel_path,
                qualified_name=name,
                short_name=name,
                kind=kind,
                signature=sig,
                line_start=start_ln,
                line_end=end_ln,
                byte_start=b_start,
                byte_end=b_end,
                span_sha256=sha256_text(snippet),
                text_tokens=count_text_tokens(snippet),
            )
        )
    return imports, symbols


def _analyze_json_keys(rel_path: str, text: str) -> list[SymbolInfo]:
    import json as _json
    try:
        data = _json.loads(text)
    except Exception:
        return _analyze_generic_blocks(rel_path, text)
    if not isinstance(data, dict):
        return _analyze_generic_blocks(rel_path, text)
    lines = text.splitlines()
    symbols: list[SymbolInfo] = []
    for k in list(data.keys())[:40]:
        needle = f'"{k}"'
        ln_no = next((idx + 1 for idx, ln in enumerate(lines) if needle in ln), 1)
        val = data[k]
        vdesc = f"list[{len(val)}]" if isinstance(val, list) else (f"dict[{len(val)}]" if isinstance(val, dict) else type(val).__name__)
        snippet, b_start, b_end = slice_lines_with_bytes(text, ln_no, min(len(lines), ln_no + 8))
        symbols.append(
            SymbolInfo(
                path=rel_path,
                qualified_name=str(k),
                short_name=str(k),
                kind="constant",
                signature=f"{k}: {vdesc}",
                line_start=ln_no,
                line_end=min(len(lines), ln_no + 8),
                byte_start=b_start,
                byte_end=b_end,
                span_sha256=sha256_text(snippet),
                text_tokens=count_text_tokens(snippet),
            )
        )
    return symbols or _analyze_generic_blocks(rel_path, text)


def _analyze_generic_blocks(rel_path: str, text: str, chunk_lines: int = 80) -> list[SymbolInfo]:
    lines = text.splitlines()
    if not lines:
        return []
    symbols: list[SymbolInfo] = []
    # For markdown, split by headings if present
    heading_starts = [idx + 1 for idx, ln in enumerate(lines) if ln.lstrip().startswith("#")]
    if rel_path.endswith(".md") and heading_starts:
        bounds = heading_starts + [len(lines) + 1]
        for k in range(len(heading_starts)):
            s = bounds[k]
            e = bounds[k + 1] - 1
            title = lines[s - 1].lstrip("#").strip()[:80] or f"Section_{k + 1}"
            snippet, b_start, b_end = slice_lines_with_bytes(text, s, e)
            symbols.append(
                SymbolInfo(
                    path=rel_path,
                    qualified_name=title,
                    short_name=title,
                    kind="section",
                    signature=lines[s - 1].strip()[:120],
                    line_start=s,
                    line_end=e,
                    byte_start=b_start,
                    byte_end=b_end,
                    span_sha256=sha256_text(snippet),
                    text_tokens=count_text_tokens(snippet),
                )
            )
        return symbols

    for start in range(1, len(lines) + 1, chunk_lines):
        end = min(len(lines), start + chunk_lines - 1)
        snippet, b_start, b_end = slice_lines_with_bytes(text, start, end)
        label = f"L{start}-L{end}"
        symbols.append(
            SymbolInfo(
                path=rel_path,
                qualified_name=label,
                short_name=label,
                kind="section",
                signature=f"lines {start}..{end}",
                line_start=start,
                line_end=end,
                byte_start=b_start,
                byte_end=b_end,
                span_sha256=sha256_text(snippet),
                text_tokens=count_text_tokens(snippet),
            )
        )
    return symbols


def normalize_rel_path(workspace_root: Path, file_path: str | Path) -> tuple[str, Path]:
    p = Path(file_path)
    if not p.is_absolute():
        p = (workspace_root / p).resolve()
    else:
        p = p.resolve()
    try:
        rel = p.relative_to(workspace_root.resolve()).as_posix()
    except ValueError:
        rel = p.name
    return rel, p


def discover_workspace_files(workspace_root: Path, max_files: int = 80) -> list[Path]:
    found: list[Path] = []
    root = workspace_root.resolve()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            if p.suffix.lower() in SUPPORTED_CODE_EXTS and p.stat().st_size <= 1_500_000:
                found.append(p)
                if len(found) >= max_files:
                    return found
    return found


def analyze_files(workspace_root: str | Path, file_paths: Iterable[str | Path]) -> CodebaseGraph:
    root = Path(workspace_root).resolve()
    modules: dict[str, ModuleInfo] = {}

    for fp in file_paths:
        rel, abs_p = normalize_rel_path(root, fp)
        if not abs_p.exists() or not abs_p.is_file():
            continue
        if rel in modules:
            continue
        raw = abs_p.read_text(encoding="utf-8", errors="replace")
        lang = _detect_language(abs_p)
        if lang == "python":
            imports, symbols = _analyze_python(rel, raw)
        elif lang in {"javascript", "typescript"}:
            imports, symbols = _analyze_js_ts(rel, raw)
        elif lang in {"go", "rust"}:
            imports, symbols = _analyze_go_rust(rel, raw, lang)
        elif lang == "json":
            imports, symbols = [], _analyze_json_keys(rel, raw)
        else:
            imports, symbols = [], _analyze_generic_blocks(rel, raw)

        modules[rel] = ModuleInfo(
            rel_path=rel,
            abs_path=str(abs_p),
            language=lang,
            file_sha256=sha256_text(raw),
            line_count=len(raw.splitlines()),
            char_count=len(raw),
            text_tokens=count_text_tokens(raw),
            raw_text=raw,
            imports=imports,
            symbols=symbols,
        )

    edges = _build_dependency_edges(modules)
    return CodebaseGraph(workspace_root=str(root), modules=modules, edges=edges)


def _resolve_import_target(source_rel: str, imp: str, modules: dict[str, ModuleInfo]) -> str | None:
    if not imp:
        return None
    src_dir = Path(source_rel).parent
    # Relative JS/TS import: ./foo or ../bar
    if imp.startswith("./") or imp.startswith("../"):
        base = (src_dir / imp).as_posix()
        # Normalize .. segments
        parts: list[str] = []
        for part in base.split("/"):
            if part == "..":
                if parts:
                    parts.pop()
            elif part and part != ".":
                parts.append(part)
        norm = "/".join(parts)
        for cand in (norm, f"{norm}.ts", f"{norm}.tsx", f"{norm}.js", f"{norm}.mjs", f"{norm}.cjs", f"{norm}/index.ts", f"{norm}/index.js"):
            if cand in modules:
                return cand
        return None

    # Relative Python import: .foo or ..bar
    if imp.startswith("."):
        dots = len(imp) - len(imp.lstrip("."))
        rest = imp.lstrip(".").replace(".", "/")
        base_parts = list(src_dir.parts)
        up = max(0, dots - 1)
        if up <= len(base_parts):
            base_parts = base_parts[: len(base_parts) - up]
        prefix = "/".join(base_parts)
        cand_base = f"{prefix}/{rest}".strip("/") if rest else prefix
        for cand in (f"{cand_base}.py", f"{cand_base}/__init__.py"):
            if cand in modules:
                return cand
        # Maybe last segment was a symbol name inside module
        if "/" in cand_base:
            parent_mod = cand_base.rsplit("/", 1)[0]
            if f"{parent_mod}.py" in modules:
                return f"{parent_mod}.py"
        return None

    # Absolute Python module match by path suffix or stem
    as_path = imp.replace(".", "/")
    for rel in modules:
        rel_no_ext = rel[:-3] if rel.endswith(".py") else rel
        if rel_no_ext == as_path or rel_no_ext.endswith("/" + as_path):
            return rel
        if "/" in as_path:
            parent = as_path.rsplit("/", 1)[0]
            if rel_no_ext == parent or rel_no_ext.endswith("/" + parent):
                return rel
    return None


def _build_dependency_edges(modules: dict[str, ModuleInfo]) -> list[GraphEdge]:
    edges: list[GraphEdge] = []
    seen: set[tuple[str, str, str]] = set()

    # Map unique symbol names -> defining module(s)
    sym_defs: dict[str, list[str]] = {}
    for rel, mod in modules.items():
        for sym in mod.symbols:
            if sym.kind in {"class", "function"} and len(sym.short_name) >= 3:
                sym_defs.setdefault(sym.short_name, []).append(rel)

    for rel, mod in modules.items():
        # 1. Import edges
        for imp in mod.imports:
            target = _resolve_import_target(rel, imp, modules)
            if target and target != rel:
                key = (rel, target, "import")
                if key not in seen:
                    seen.add(key)
                    edges.append(GraphEdge(source=rel, target=target, kind="import", label=imp.split(".")[-1], weight=1.0))

        # 2. Inheritance edges
        for sym in mod.symbols:
            for base in sym.bases:
                base_clean = base.split(".")[-1]
                for target in sym_defs.get(base_clean, []):
                    if target != rel:
                        key = (rel, target, "inherit")
                        if key not in seen:
                            seen.add(key)
                            edges.append(GraphEdge(source=rel, target=target, kind="inherit", label=base_clean, weight=1.2))

        # 3. Cross-file symbol call edges (only for unambiguous or imported targets)
        imported_targets = {e.target for e in edges if e.source == rel and e.kind == "import"}
        for sym in mod.symbols:
            for call_name in sym.calls:
                definers = sym_defs.get(call_name, [])
                if not definers:
                    continue
                chosen: list[str] = []
                if len(definers) == 1:
                    chosen = definers
                else:
                    chosen = [d for d in definers if d in imported_targets]
                for target in chosen:
                    if target != rel:
                        key = (rel, target, f"call:{call_name}")
                        if key not in seen:
                            seen.add(key)
                            edges.append(GraphEdge(source=rel, target=target, kind="call", label=call_name, weight=0.85))

    return edges


def symbol_salience(sym: SymbolInfo) -> tuple[int, int, int, int]:
    """Rank symbols by architectural importance: public classes/functions over private constants."""
    is_public = 0 if sym.short_name.startswith("_") else 1
    kind_rank = {
        "class": 5,
        "function": 4,
        "method": 3,
        "constant": 2,
        "section": 1,
    }.get(sym.kind, 0)
    span_lines = max(1, sym.line_end - sym.line_start + 1)
    # Dunder methods like __init__ rank below public domain methods
    if sym.short_name.startswith("__") and sym.short_name.endswith("__"):
        is_public = 0
        kind_rank = 1
    return (is_public, kind_rank, min(sym.complexity, 30), min(span_lines, 500))


def rank_module_symbols(symbols: list[SymbolInfo]) -> list[SymbolInfo]:
    """Return symbols sorted by architectural salience descending."""
    return sorted(symbols, key=lambda s: (symbol_salience(s), -s.line_start), reverse=True)


def extract_skeleton_lines(mod: ModuleInfo, max_lines: int = 240) -> list[tuple[int, str]]:
    """Extract a high-signal structural skeleton with exact original line numbers.

    Preserves imports, class/function/method signatures, first-line docstrings,
    high-entropy public constants, and raise/return guard lines so oversized
    GLANCE modules fit crisply on visual sheets without mid-identifier wrapping.
    """
    raw_lines = mod.raw_text.splitlines()
    if len(raw_lines) <= max_lines:
        return [(i + 1, ln) for i, ln in enumerate(raw_lines)]

    keep: set[int] = set()
    # Keep header comments / imports (first 25 lines)
    for i in range(1, min(len(raw_lines), 25) + 1):
        txt = raw_lines[i - 1].strip()
        if txt.startswith(("import ", "from ", "\"\"\"", "'''", "#")) or i <= 6:
            keep.add(i)

    # Keep all top-salience symbol headers + docstrings + key raise/return lines
    for sym in rank_module_symbols(mod.symbols):
        if len(keep) >= max_lines - 10:
            break
        keep.add(sym.line_start)
        # Keep multi-line signature continuation + docstring line
        for ln in range(sym.line_start + 1, min(sym.line_end, sym.line_start + 4) + 1):
            t = raw_lines[ln - 1].strip()
            if t and (t.startswith(('"""', "'''", ") ->", "):", "@")) or t.endswith((":", ","))):
                keep.add(ln)
        # Keep high-entropy raise / error lines inside public functions/methods
        if not sym.short_name.startswith("_") and sym.kind in {"function", "method"}:
            for ln in range(sym.line_start, sym.line_end + 1):
                t = raw_lines[ln - 1].strip()
                if t.startswith(("raise ", "return ")):
                    keep.add(ln)
                    if len(keep) >= max_lines:
                        break

    ordered = sorted(ln for ln in keep if 1 <= ln <= len(raw_lines))[:max_lines]
    return [(ln, raw_lines[ln - 1]) for ln in ordered]

