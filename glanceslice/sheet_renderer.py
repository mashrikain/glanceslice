"""Adaptive Multi-Tier Visual Sheet Renderer (Plane B).

Renders CRISP code blocks (high legibility), GLANCE background code, and
non-code session history/logs onto provider-sized PNG sheets with syntax
highlighting and inline short anchor badges (S01, H01...) in the gutter.
Always renders fresh from lossless source text (never from prior images).
"""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path
from typing import Any, Sequence

from PIL import Image, ImageDraw, ImageFont
from pygments import lex
from pygments.lexers import JavascriptLexer, PythonLexer, TextLexer, TypeScriptLexer
from pygments.token import Token

from .analyzer import ModuleInfo
from .packer import PackingSolution, solve_optimal_packing
from .schema import AnchorRecord, HistoryItem, PriorityTier

# Crisp light-editorial high-contrast sheet palette (proven highest OCR legibility in THESIS.md)
SHEET_PALETTE = {
    "bg": "#FCFDFE",
    "header_bg": "#083090",
    "header_fg": "#FFFFFF",
    "header_accent": "#FFD84D",
    "gutter_bg": "#F1F5FC",
    "gutter_fg": "#64748B",
    "divider": "#CBD5E1",
    "badge_bg": "#083090",
    "badge_fg": "#FFD84D",
    "section_bg": "#E8F0FE",
    "section_fg": "#083090",
    "text": "#111827",
    "comment": "#1D6F42",
    "keyword": "#0A4FD6",
    "builtin": "#0B7285",
    "function": "#6D28D9",
    "class": "#9D174D",
    "string": "#B42318",
    "number": "#9A3412",
    "operator": "#374151",
    "decorator": "#B45309",
}


@dataclasses.dataclass
class SheetLine:
    gutter: str
    text: str
    colors: list[str]
    is_header: bool = False
    badge: str = ""
    anchor_short_id: str = ""


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    paths = (
        [r"C:\Windows\Fonts\consolab.ttf", r"C:\Windows\Fonts\CascadiaMono.ttf"]
        if bold
        else [r"C:\Windows\Fonts\CascadiaMono.ttf", r"C:\Windows\Fonts\consola.ttf"]
    )
    for p in paths:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _lexer_for(language: str):
    if language == "python":
        return PythonLexer()
    if language == "typescript":
        return TypeScriptLexer()
    if language == "javascript":
        return JavascriptLexer()
    return TextLexer()


def _token_color(ttype: Any) -> str:
    if ttype in Token.Comment:
        return SHEET_PALETTE["comment"]
    if ttype in Token.Keyword:
        return SHEET_PALETTE["keyword"]
    if ttype in Token.Name.Builtin:
        return SHEET_PALETTE["builtin"]
    if ttype in Token.Name.Function:
        return SHEET_PALETTE["function"]
    if ttype in Token.Name.Class:
        return SHEET_PALETTE["class"]
    if ttype in Token.Name.Decorator:
        return SHEET_PALETTE["decorator"]
    if ttype in Token.Literal.String:
        return SHEET_PALETTE["string"]
    if ttype in Token.Literal.Number:
        return SHEET_PALETTE["number"]
    if ttype in Token.Operator or ttype in Token.Punctuation:
        return SHEET_PALETTE["operator"]
    return SHEET_PALETTE["text"]


def _highlight_lines(source: str, language: str) -> list[tuple[str, list[str]]]:
    source = source.expandtabs(4)
    out: list[tuple[str, list[str]]] = []
    chars: list[str] = []
    cols: list[str] = []
    for ttype, val in lex(source, _lexer_for(language)):
        c = _token_color(ttype)
        for ch in val:
            if ch == "\n":
                if chars and chars[-1] == "\r":
                    chars.pop()
                    cols.pop()
                out.append(("".join(chars), cols))
                chars = []
                cols = []
            else:
                chars.append(ch)
                cols.append(c)
    if chars or not out:
        out.append(("".join(chars), cols))
    return out


def _draw_runs(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    text: str,
    colors: Sequence[str],
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    char_w: float,
) -> None:
    if not text:
        return
    # Merge adjacent characters with identical color for fast Pillow drawing
    run_start = 0
    cur_color = colors[0] if colors else SHEET_PALETTE["text"]
    n = len(text)
    for i in range(1, n + 1):
        c = colors[i] if i < len(colors) else SHEET_PALETTE["text"]
        if i == n or c != cur_color:
            segment = text[run_start:i]
            draw.text((x + run_start * char_w, y), segment, fill=cur_color, font=font)
            run_start = i
            cur_color = c


def _build_code_sheet_lines(
    modules: list[tuple[ModuleInfo, PriorityTier, list[AnchorRecord]]],
    max_chars: int,
) -> list[SheetLine]:
    result: list[SheetLine] = []
    for mod, tier, sym_anchors in modules:
        sym_start_badge: dict[int, str] = {a.line_start: a.short_id for a in sym_anchors}
        header_txt = f"=== {mod.rel_path} [{tier.value}] ({mod.line_count}L, {mod.text_tokens}t) ==="
        result.append(SheetLine(gutter="FILE", text=header_txt[:max_chars], colors=[SHEET_PALETTE["section_fg"]] * min(len(header_txt), max_chars), is_header=True))

        styled = _highlight_lines(mod.raw_text, mod.language)
        for idx, (line_text, line_cols) in enumerate(styled, start=1):
            badge = sym_start_badge.get(idx, "")
            if not line_text:
                result.append(SheetLine(gutter=f"{idx:4d}", text="", colors=[], badge=badge, anchor_short_id=badge))
                continue
            pos = 0
            cont = 0
            while pos < len(line_text):
                chunk = line_text[pos : pos + max_chars]
                chunk_cols = line_cols[pos : pos + max_chars]
                gutter = f"{idx:4d}" if cont == 0 else "  ↳ "
                result.append(
                    SheetLine(
                        gutter=gutter,
                        text=chunk,
                        colors=chunk_cols,
                        badge=badge if cont == 0 else "",
                        anchor_short_id=badge if cont == 0 else "",
                    )
                )
                pos += max_chars
                cont += 1
    return result


def _build_history_sheet_lines(
    history_items: list[tuple[HistoryItem, AnchorRecord]],
    max_chars: int,
) -> list[SheetLine]:
    result: list[SheetLine] = []
    for item, anchor in history_items:
        hdr = f"[{anchor.short_id}] {item.kind.upper()} · T{item.turn_index} · {item.title}"
        result.append(
            SheetLine(
                gutter=anchor.short_id,
                text=hdr[:max_chars],
                colors=[SHEET_PALETTE["section_fg"]] * min(len(hdr), max_chars),
                is_header=True,
                badge=anchor.short_id,
                anchor_short_id=anchor.short_id,
            )
        )
        for ln_no, raw_ln in enumerate(item.content.splitlines() or [""], start=1):
            ln = raw_ln.expandtabs(4)
            pos = 0
            while pos < max(1, len(ln)):
                chunk = ln[pos : pos + max_chars]
                col = SHEET_PALETTE["string"] if item.kind == "error" else SHEET_PALETTE["text"]
                result.append(
                    SheetLine(
                        gutter=f"{ln_no:3d}" if pos == 0 else " ↳ ",
                        text=chunk,
                        colors=[col] * len(chunk),
                    )
                )
                pos += max_chars
    return result


def _render_sheet_pages(
    lines: list[SheetLine],
    packing: PackingSolution,
    out_dir: Path,
    prefix: str,
    title_label: str,
    max_pages: int,
) -> list[dict[str, Any]]:
    if not lines:
        return []
    per_page = packing.columns * packing.rows_per_column
    total_pages = min(max_pages, max(1, math.ceil(len(lines) / per_page)))
    font = _font(packing.font_px, bold=False)
    font_bold = _font(packing.font_px, bold=True)
    font_hdr = _font(max(14, int(packing.header_px * 0.40)), bold=True)
    char_w = max(4.0, 0.60 * packing.font_px)
    line_h = max(8.0, 1.28 * packing.font_px)

    outputs: list[dict[str, Any]] = []
    for p_idx in range(total_pages):
        page_slice = lines[p_idx * per_page : (p_idx + 1) * per_page]
        img = Image.new("RGB", (packing.width, packing.height), SHEET_PALETTE["bg"])
        draw = ImageDraw.Draw(img)

        # Blueprint header bar
        draw.rectangle([0, 0, packing.width, packing.header_px], fill=SHEET_PALETTE["header_bg"])
        hdr_text = f"GLANCESLICE  ·  {title_label}  ·  PAGE {p_idx + 1}/{total_pages}  ({packing.font_px}px, {packing.columns} col)"
        draw.text((packing.margin, int(packing.header_px * 0.28)), hdr_text, fill=SHEET_PALETTE["header_fg"], font=font_hdr)

        anchor_bboxes: dict[str, list[int]] = {}
        for col_idx in range(packing.columns):
            col_lines = page_slice[col_idx * packing.rows_per_column : (col_idx + 1) * packing.rows_per_column]
            if not col_lines:
                continue
            cx = packing.margin + col_idx * (packing.column_width + packing.gap)
            # Column gutter strip
            draw.rectangle(
                [cx, packing.header_px + 4, cx + packing.gutter_px, packing.height - 16],
                fill=SHEET_PALETTE["gutter_bg"],
            )
            if col_idx > 0:
                dx = cx - packing.gap // 2
                draw.line([(dx, packing.header_px + 4), (dx, packing.height - 16)], fill=SHEET_PALETTE["divider"], width=1)

            for r_idx, sl in enumerate(col_lines):
                y = packing.header_px + 8 + r_idx * line_h
                if sl.is_header:
                    draw.rectangle(
                        [cx, y, cx + packing.column_width, y + line_h],
                        fill=SHEET_PALETTE["section_bg"],
                    )
                    draw.text((cx + 4, y + 1), sl.gutter, fill=SHEET_PALETTE["header_bg"], font=font_bold)
                    draw.text((cx + packing.gutter_px + 4, y + 1), sl.text, fill=SHEET_PALETTE["section_fg"], font=font_bold)
                else:
                    if sl.badge:
                        draw.rectangle(
                            [cx + 2, y + 1, cx + packing.gutter_px - 2, y + line_h - 1],
                            fill=SHEET_PALETTE["badge_bg"],
                        )
                        draw.text((cx + 5, y + 1), sl.badge, fill=SHEET_PALETTE["badge_fg"], font=font_bold)
                        anchor_bboxes[sl.anchor_short_id] = [int(cx), int(y), int(packing.column_width), int(line_h * 3)]
                    else:
                        draw.text((cx + 4, y + 1), sl.gutter, fill=SHEET_PALETTE["gutter_fg"], font=font)
                    _draw_runs(draw, cx + packing.gutter_px + 4, y + 1, sl.text, sl.colors, font, char_w)

        out_path = out_dir / f"{prefix}_{p_idx + 1:02d}.png"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(out_path, format="PNG", optimize=True)
        outputs.append(
            {
                "path": str(out_path),
                "width": packing.width,
                "height": packing.height,
                "font_px": packing.font_px,
                "columns": packing.columns,
                "wrap_ratio": packing.wrap_ratio,
                "anchor_bboxes": anchor_bboxes,
            }
        )
    return outputs


def render_adaptive_sheets(
    out_dir: Path,
    code_modules: list[tuple[ModuleInfo, PriorityTier, list[AnchorRecord]]],
    history_entries: list[tuple[HistoryItem, AnchorRecord]],
    canvas_width: int,
    canvas_height: int,
    max_sheet_pages: int = 4,
) -> list[dict[str, Any]]:
    """Render CRISP/GLANCE code sheets and prose/log history sheets within page budget."""
    rendered: list[dict[str, Any]] = []
    remaining_pages = max(0, max_sheet_pages)

    # Reserve 1 page for non-code history if present
    hist_budget = 1 if (history_entries and remaining_pages >= 1) else 0
    code_budget = max(0, remaining_pages - hist_budget)

    if code_modules and code_budget > 0:
        raw_lengths = [len(ln.expandtabs(4)) for mod, _, _ in code_modules for ln in mod.raw_text.splitlines()]
        # CRISP modules prefer slightly larger min font when space permits
        has_crisp = any(t == PriorityTier.CRISP for _, t, _ in code_modules)
        packing = solve_optimal_packing(
            line_lengths=raw_lengths,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            max_pages=code_budget,
            min_font_px=13 if has_crisp else 11,
            max_font_px=22,
        )
        code_lines = _build_code_sheet_lines(code_modules, max_chars=packing.chars_per_row)
        rendered.extend(
            _render_sheet_pages(
                lines=code_lines,
                packing=packing,
                out_dir=out_dir,
                prefix="code_sheet",
                title_label="ADAPTIVE CODE SHEET (CRISP + GLANCE)",
                max_pages=code_budget,
            )
        )

    if history_entries and hist_budget > 0:
        hist_lengths = [
            len(ln.expandtabs(4))
            for item, _ in history_entries
            for ln in (item.content.splitlines() or [""])
        ]
        h_pack = solve_optimal_packing(
            line_lengths=hist_lengths,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            max_pages=hist_budget,
            min_font_px=13,
            max_font_px=22,
        )
        hist_lines = _build_history_sheet_lines(history_entries, max_chars=h_pack.chars_per_row)
        rendered.extend(
            _render_sheet_pages(
                lines=hist_lines,
                packing=h_pack,
                out_dir=out_dir,
                prefix="history_sheet",
                title_label="VISUAL SEMANTIC HISTORY & LOGS",
                max_pages=hist_budget,
            )
        )

    return rendered
