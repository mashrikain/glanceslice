"""Wrap-penalty optimal visual sheet layout solver.

Directly generalizes the mathematical formulation from THESIS.md:
  column_width(c) = (W - 2m - (c - 1)g) / c
  chars_per_row(c, f) = floor((column_width(c) - G) / (alpha * f))
  visual_rows(c, f) = sum_i max(1, ceil(L_i / chars_per_row(c, f)))
  pages(c, f) = ceil(visual_rows(c, f) / (c * rows_per_column(f)))

Finds the largest readable monospace font size and column count that fits
within the target page budget and provider canvas without excessive wrapping.
"""

from __future__ import annotations

import dataclasses
import math
from typing import Sequence


@dataclasses.dataclass(frozen=True)
class PackingSolution:
    width: int
    height: int
    font_px: int
    columns: int
    chars_per_row: int
    rows_per_column: int
    visual_rows: int
    wrapped_lines: int
    wrap_ratio: float
    pages: int
    column_width: int
    margin: int
    gap: int
    gutter_px: int
    header_px: int


def solve_optimal_packing(
    line_lengths: Sequence[int],
    canvas_width: int,
    canvas_height: int,
    max_pages: int = 3,
    min_font_px: int = 12,
    max_font_px: int = 26,
    alpha: float = 0.60,
    beta: float = 1.28,
    max_wrap_ratio: float = 0.22,
) -> PackingSolution:
    """Choose (font_px, columns) maximizing glyph legibility within max_pages."""
    lengths = list(line_lengths) if line_lengths else [1]
    total_lines = len(lengths)
    margin = max(24, int(canvas_width * 0.02))
    gap = max(16, int(canvas_width * 0.014))
    header_px = max(56, int(canvas_height * 0.055))
    footer_px = max(24, int(canvas_height * 0.024))
    usable_h = max(120, canvas_height - header_px - footer_px)

    best: PackingSolution | None = None
    fallback: PackingSolution | None = None

    for font_px in range(max_font_px, min_font_px - 1, -1):
        char_w = max(4.0, alpha * font_px)
        line_h = max(8.0, beta * font_px)
        rows_per_col = max(1, int(math.floor(usable_h / line_h)))
        gutter_px = int(math.ceil(char_w * 6.5))

        for cols in range(1, 8):
            col_w = int((canvas_width - 2 * margin - (cols - 1) * gap) / cols)
            if col_w <= gutter_px + int(char_w * 28):
                continue
            chars_per_row = int(math.floor((col_w - gutter_px) / char_w))
            if chars_per_row < 28:
                continue

            vis_rows = 0
            wrapped = 0
            for ln_len in lengths:
                if ln_len <= chars_per_row:
                    vis_rows += 1
                else:
                    vis_rows += math.ceil(ln_len / chars_per_row)
                    wrapped += 1

            pages = max(1, math.ceil(vis_rows / (cols * rows_per_col)))
            wrap_ratio = wrapped / max(1, total_lines)

            cand = PackingSolution(
                width=canvas_width,
                height=canvas_height,
                font_px=font_px,
                columns=cols,
                chars_per_row=chars_per_row,
                rows_per_column=rows_per_col,
                visual_rows=vis_rows,
                wrapped_lines=wrapped,
                wrap_ratio=round(wrap_ratio, 4),
                pages=pages,
                column_width=col_w,
                margin=margin,
                gap=gap,
                gutter_px=gutter_px,
                header_px=header_px,
            )

            if fallback is None or (cand.pages, -cand.font_px, cand.wrap_ratio) < (
                fallback.pages, -fallback.font_px, fallback.wrap_ratio
            ):
                fallback = cand

            if pages <= max_pages and wrap_ratio <= max_wrap_ratio:
                # Maximize font_px first, then minimize pages, then minimize wrap_ratio
                if best is None or (cand.font_px, -cand.pages, -cand.wrap_ratio) > (
                    best.font_px, -best.pages, -best.wrap_ratio
                ):
                    best = cand

        if best is not None:
            return best

    assert fallback is not None
    return fallback
