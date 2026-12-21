"""Blueprint Master Architecture Flowchart Map Renderer (master_map.png).

Renders a single high-resolution cobalt-blueprint topological flowchart showing:
- Agent objective, generation lineage, and token budget banner
- Every active module as a structured card node with priority border color:
    * VERBATIM -> Ticket Yellow (#FFD84D)
    * CRISP    -> Bright Cyan/White (#7BE3FF / #FFFFFF)
    * GLANCE   -> Muted Steel (#8AA8E6)
- Key symbols inside each card with short citable anchor badges (S01, S02...)
- Directed dependency arrows (import / call / inherit) across topological layers
- Bottom timeline strip of decisions, open blockers, and visual history anchors (H01..)
- Returns exact pixel bounding boxes [x, y, w, h] for every module and symbol node.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .analyzer import CodebaseGraph
from .priority import ModulePriorityPlan
from .schema import AnchorRecord, PriorityTier

BLUEPRINT_BG = "#083090"
BLUEPRINT_GRID = "#1242B0"
BLUEPRINT_GRID_MAJOR = "#1A51CC"
CARD_BG_VERBATIM = "#0C2569"
CARD_BG_CRISP = "#0B2975"
CARD_BG_GLANCE = "#092363"
BORDER_VERBATIM = "#FFD84D"
BORDER_CRISP = "#8CE6FF"
BORDER_GLANCE = "#5E84D4"
TEXT_WHITE = "#F8FAFF"
TEXT_MUTED = "#B8CCF5"
TEXT_YELLOW = "#FFD84D"
TEXT_CYAN = "#7BE3FF"
BADGE_BG_YELLOW = "#FFD84D"
BADGE_BG_CYAN = "#1858B8"
BADGE_TEXT_DARK = "#061C54"
ARROW_CALL = "#FFD84D"
ARROW_IMPORT = "#8CE6FF"
ARROW_INHERIT = "#FF8FA3"


def _load_font(size: int, bold: bool = False, sans: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates: list[str]
    if sans:
        candidates = (
            [r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf"]
            if bold
            else [r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf"]
        )
    else:
        candidates = (
            [r"C:\Windows\Fonts\consolab.ttf", r"C:\Windows\Fonts\CascadiaMono.ttf"]
            if bold
            else [r"C:\Windows\Fonts\CascadiaMono.ttf", r"C:\Windows\Fonts\consola.ttf"]
        )
    for c in candidates:
        p = Path(c)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max(1, max_chars - 1)] + "…"


def _topological_layers(
    active_rels: list[str],
    graph: CodebaseGraph,
    plans: dict[str, ModulePriorityPlan],
) -> list[list[str]]:
    """Assign modules to left-to-right columns so entrypoints flow into dependencies."""
    active_set = set(active_rels)
    indeg: dict[str, int] = {r: 0 for r in active_rels}
    adj: dict[str, list[str]] = defaultdict(list)

    for e in graph.edges:
        if e.source in active_set and e.target in active_set and e.source != e.target:
            if e.target not in adj[e.source]:
                adj[e.source].append(e.target)
                indeg[e.target] += 1

    # Kahn's layering with cycle-breaking by highest priority score
    layer_idx: dict[str, int] = {}
    remaining = set(active_rels)
    q = deque(sorted([r for r in active_rels if indeg[r] == 0], key=lambda r: (-plans[r].score, r)))
    while remaining:
        if not q:
            # Break cycle by picking highest-priority remaining node
            pick = max(remaining, key=lambda r: (plans[r].score, -indeg[r]))
            q.append(pick)
        u = q.popleft()
        if u not in remaining:
            continue
        remaining.remove(u)
        layer_idx.setdefault(u, 0)
        for v in adj[u]:
            if v in remaining:
                layer_idx[v] = max(layer_idx.get(v, 0), layer_idx[u] + 1)
                indeg[v] = max(0, indeg[v] - 1)
                if indeg[v] == 0:
                    q.append(v)

    by_layer: dict[int, list[str]] = defaultdict(list)
    for r in active_rels:
        by_layer[layer_idx.get(r, 0)].append(r)

    # Cap max columns at 4 by folding deep tails gracefully so cards stay crisp and wide
    raw_layers = [sorted(by_layer[k], key=lambda r: (-plans[r].score, r)) for k in sorted(by_layer)]
    if len(raw_layers) <= 4:
        return raw_layers
    merged: list[list[str]] = raw_layers[:3] + [[]]
    for extra in raw_layers[3:]:
        merged[3].extend(extra)
    return merged


def render_master_flowchart(
    output_path: Path,
    graph: CodebaseGraph,
    plans: dict[str, ModulePriorityPlan],
    anchors: list[AnchorRecord],
    control_plane: dict[str, Any],
    width: int = 1568,
    height: int = 1064,
) -> dict[str, Any]:
    """Render master_map.png and return metadata including exact node bounding boxes."""
    img = Image.new("RGB", (width, height), BLUEPRINT_BG)
    draw = ImageDraw.Draw(img)

    # Subtle blueprint coordinate grid
    step = 28
    for x in range(0, width, step):
        col = BLUEPRINT_GRID_MAJOR if (x % (step * 4) == 0) else BLUEPRINT_GRID
        draw.line([(x, 0), (x, height)], fill=col, width=1)
    for y in range(0, height, step):
        col = BLUEPRINT_GRID_MAJOR if (y % (step * 4) == 0) else BLUEPRINT_GRID
        draw.line([(0, y), (width, y)], fill=col, width=1)

    # Registration corner crosshairs
    for cx, cy in ((22, 22), (width - 22, 22), (22, height - 22), (width - 22, height - 22)):
        draw.line([(cx - 9, cy), (cx + 9, cy)], fill=TEXT_WHITE, width=2)
        draw.line([(cx, cy - 9), (cx, cy + 9)], fill=TEXT_WHITE, width=2)

    scale = width / 1568.0
    f_title = _load_font(max(18, int(24 * scale)), bold=True, sans=True)
    f_sub = _load_font(max(12, int(14 * scale)), bold=False, sans=True)
    f_card_hdr = _load_font(max(13, int(15 * scale)), bold=True, sans=False)
    f_sym = _load_font(max(11, int(13 * scale)), bold=False, sans=False)
    f_badge = _load_font(max(10, int(12 * scale)), bold=True, sans=False)
    f_small = _load_font(max(10, int(11 * scale)), bold=False, sans=True)

    # Top Header Banner
    pad = int(32 * scale)
    banner_h = int(96 * scale)
    draw.rectangle(
        [pad, int(18 * scale), width - pad, int(18 * scale) + banner_h],
        fill="#06226B",
        outline=TEXT_WHITE,
        width=2,
    )
    gen = control_plane.get("generation", 1)
    snap_id = control_plane.get("snapshot_id", "snap")
    parent_id = control_plane.get("parent_snapshot_id")
    lineage = f"GEN {gen} ({snap_id})" + (f" ← {parent_id}" if parent_id else " · ROOT")
    draw.text((pad + int(16 * scale), int(26 * scale)), f"GLANCESLICE ARCHITECTURE MAP  |  {lineage}", fill=TEXT_YELLOW, font=f_title)
    obj = _truncate(str(control_plane.get("objective", "")), int(115 * scale))
    draw.text((pad + int(16 * scale), int(58 * scale)), f"OBJECTIVE: {obj}", fill=TEXT_WHITE, font=f_sub)

    # Legend on top right
    legend_y = int(84 * scale)
    lx = pad + int(16 * scale)
    for col, lbl in (
        (BORDER_VERBATIM, "VERBATIM (Active Exact)"),
        (BORDER_CRISP, "CRISP (High-Res / Auto-Promoted)"),
        (BORDER_GLANCE, "GLANCE (Background Map)"),
        (ARROW_CALL, "──▶ Call Edge"),
        (ARROW_IMPORT, "──▶ Import Edge"),
    ):
        draw.rectangle([lx, legend_y + 3, lx + int(12 * scale), legend_y + int(13 * scale)], fill=col)
        draw.text((lx + int(18 * scale), legend_y), lbl, fill=TEXT_MUTED, font=f_small)
        lx += int((len(lbl) * 7.2 + 34) * scale)

    # Bottom Timeline / History / Decisions Strip
    footer_h = int(128 * scale)
    footer_y0 = height - footer_h - int(18 * scale)
    draw.rectangle(
        [pad, footer_y0, width - pad, height - int(18 * scale)],
        fill="#06226B",
        outline=BORDER_CRISP,
        width=2,
    )
    draw.text((pad + int(14 * scale), footer_y0 + int(8 * scale)), "SESSION CONTROL & HISTORY TIMELINE (Expand any H-ID or S-ID via glanceslice_expand)", fill=TEXT_YELLOW, font=f_badge)

    # Split footer into Decisions/Blockers (left) and History Anchors (right)
    mid_x = width // 2
    draw.line([(mid_x, footer_y0 + int(28 * scale)), (mid_x, height - int(24 * scale))], fill=BLUEPRINT_GRID_MAJOR, width=1)

    decisions = control_plane.get("decisions", [])[:3]
    blockers = control_plane.get("open_blockers", [])[:2]
    fy = footer_y0 + int(30 * scale)
    for d in decisions:
        draw.text((pad + int(14 * scale), fy), _truncate(f"✓ {d}", 72), fill=TEXT_WHITE, font=f_small)
        fy += int(17 * scale)
    for b in blockers:
        draw.text((pad + int(14 * scale), fy), _truncate(f"! BLOCKER: {b}", 72), fill=TEXT_YELLOW, font=f_small)
        fy += int(17 * scale)

    hist_anchors = [a for a in anchors if a.kind == "history"][:5]
    hy = footer_y0 + int(30 * scale)
    for ha in hist_anchors:
        draw.rectangle([mid_x + int(12 * scale), hy, mid_x + int(52 * scale), hy + int(15 * scale)], fill=BADGE_BG_CYAN)
        draw.text((mid_x + int(16 * scale), hy + 1), ha.short_id, fill=TEXT_WHITE, font=f_small)
        draw.text((mid_x + int(58 * scale), hy + 1), _truncate(f"{ha.qualified_name} ({ha.text_tokens}t)", 62), fill=TEXT_MUTED, font=f_small)
        hy += int(18 * scale)
    if not hist_anchors:
        draw.text((mid_x + int(14 * scale), hy), "No separate prose/log history blocks in this snapshot.", fill=TEXT_MUTED, font=f_small)

    # Graph Canvas Area
    graph_y0 = int(18 * scale) + banner_h + int(20 * scale)
    graph_y1 = footer_y0 - int(18 * scale)
    graph_h = max(200, graph_y1 - graph_y0)

    active_rels = [r for r, p in plans.items() if p.effective_tier != PriorityTier.DROP]
    layers = _topological_layers(active_rels, graph, plans) if active_rels else []
    num_cols = max(1, len(layers))

    col_gap = int(42 * scale)
    row_gap = int(16 * scale)
    usable_w = width - 2 * pad - (num_cols - 1) * col_gap
    card_w = max(int(240 * scale), int(usable_w / num_cols))

    # Map anchors by module rel_path
    file_anchor_by_rel: dict[str, AnchorRecord] = {a.path: a for a in anchors if a.kind == "file"}
    sym_anchors_by_rel: dict[str, list[AnchorRecord]] = defaultdict(list)
    for a in anchors:
        if a.kind == "symbol":
            sym_anchors_by_rel[a.path].append(a)

    # Compute card rectangles
    node_boxes: dict[str, tuple[int, int, int, int]] = {}
    symbol_boxes: dict[str, list[int]] = {}

    for col_idx, col_rels in enumerate(layers):
        n_rows = max(1, len(col_rels))
        # Cap visible cards per column to 6 if massive repo
        visible_rels = col_rels[:6]
        n_vis = len(visible_rels)
        card_h = min(int(260 * scale), max(int(92 * scale), int((graph_h - (n_vis - 1) * row_gap) / n_vis)))
        total_col_h = n_vis * card_h + (n_vis - 1) * row_gap
        start_y = graph_y0 + max(0, (graph_h - total_col_h) // 2)
        x0 = pad + col_idx * (card_w + col_gap)

        for r_idx, rel in enumerate(visible_rels):
            y0 = start_y + r_idx * (card_h + row_gap)
            node_boxes[rel] = (x0, y0, x0 + card_w, y0 + card_h)

    # Draw dependency edges FIRST (behind cards so arrows never obscure text)
    edge_pairs_drawn: set[tuple[str, str]] = set()
    for e in graph.edges:
        if e.source not in node_boxes or e.target not in node_boxes:
            continue
        pair = (e.source, e.target)
        if pair in edge_pairs_drawn:
            continue
        edge_pairs_drawn.add(pair)

        sx0, sy0, sx1, sy1 = node_boxes[e.source]
        tx0, ty0, tx1, ty1 = node_boxes[e.target]
        edge_col = ARROW_CALL if e.kind == "call" else (ARROW_INHERIT if e.kind == "inherit" else ARROW_IMPORT)

        # Connect right edge -> left edge if left-to-right, else vertical/curved elbow
        if sx1 < tx0:
            p1 = (sx1, (sy0 + sy1) // 2)
            p2 = (tx0, (ty0 + ty1) // 2)
            mid = (p1[0] + p2[0]) // 2
            pts = [p1, (mid, p1[1]), (mid, p2[1]), p2]
        elif tx1 < sx0:
            # Back-edge routed slightly above
            p1 = (sx0, sy0 + int(16 * scale))
            p2 = (tx1, ty0 + int(16 * scale))
            mid = (p1[0] + p2[0]) // 2
            pts = [p1, (mid, p1[1] - int(10 * scale)), (mid, p2[1] - int(10 * scale)), p2]
        else:
            # Same column: route along right gutter
            gx = sx1 + int(16 * scale)
            p1 = (sx1, (sy0 + sy1) // 2)
            p2 = (tx1, (ty0 + ty1) // 2)
            pts = [p1, (gx, p1[1]), (gx, p2[1]), p2]

        draw.line(pts, fill=edge_col, width=2)
        # Arrowhead at p2
        ex, ey = pts[-1]
        px, py = pts[-2]
        ang = math.atan2(ey - py, ex - px)
        ah = int(9 * scale)
        left_pt = (ex - ah * math.cos(ang - 0.45), ey - ah * math.sin(ang - 0.45))
        right_pt = (ex - ah * math.cos(ang + 0.45), ey - ah * math.sin(ang + 0.45))
        draw.polygon([(ex, ey), left_pt, right_pt], fill=edge_col)

        # Short label near midpoint
        if e.label:
            lx = (pts[1][0] + pts[2][0]) // 2 + 4
            ly = (pts[1][1] + pts[2][1]) // 2 - int(7 * scale)
            draw.text((lx, ly), _truncate(e.label, 14), fill=edge_col, font=f_small)

    # Draw module cards on top of arrows
    module_bboxes_out: dict[str, list[int]] = {}
    for rel, (x0, y0, x1, y1) in node_boxes.items():
        plan = plans[rel]
        mod = graph.modules[rel]
        tier = plan.effective_tier

        if tier == PriorityTier.VERBATIM:
            bg, border, bw = CARD_BG_VERBATIM, BORDER_VERBATIM, 3
            tag_bg, tag_fg = BADGE_BG_YELLOW, BADGE_TEXT_DARK
        elif tier == PriorityTier.CRISP:
            bg, border, bw = CARD_BG_CRISP, BORDER_CRISP, 2
            tag_bg, tag_fg = BADGE_BG_CYAN, TEXT_WHITE
        else:
            bg, border, bw = CARD_BG_GLANCE, BORDER_GLANCE, 1
            tag_bg, tag_fg = "#163B8C", TEXT_MUTED

        draw.rectangle([x0, y0, x1, y1], fill=bg, outline=border, width=bw)
        module_bboxes_out[rel] = [x0, y0, x1 - x0, y1 - y0]

        # Header band inside card
        hdr_h = int(28 * scale)
        draw.rectangle([x0, y0, x1, y0 + hdr_h], fill="#071E59", outline=border, width=1)
        f_anc = file_anchor_by_rel.get(rel)
        f_badge_txt = f_anc.short_id if f_anc else "F?"
        badge_w = int(38 * scale)
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + badge_w, y0 + hdr_h - 4], fill=tag_bg)
        draw.text((x0 + 8, y0 + 6), f_badge_txt, fill=tag_fg, font=f_badge)

        max_title_chars = max(12, int((card_w - badge_w - int(84 * scale)) / (8.5 * scale)))
        draw.text((x0 + badge_w + int(10 * scale), y0 + 5), _truncate(rel, max_title_chars), fill=TEXT_WHITE, font=f_card_hdr)
        meta_txt = f"{mod.text_tokens}t"
        draw.text((x1 - int(54 * scale), y0 + 7), meta_txt, fill=TEXT_YELLOW if tier == PriorityTier.VERBATIM else TEXT_MUTED, font=f_small)

        # Tier & auto-promotion sub-banner
        tier_lbl = tier.value + (" ★AUTO" if plan.auto_promoted else "") + f" · {mod.line_count}L"
        draw.text((x0 + int(8 * scale), y0 + hdr_h + int(4 * scale)), tier_lbl, fill=border, font=f_small)

        # Top symbols inside card
        sy = y0 + hdr_h + int(22 * scale)
        row_step = int(19 * scale)
        syms = sym_anchors_by_rel.get(rel, [])
        max_sym_chars = max(14, int((card_w - int(66 * scale)) / (7.5 * scale)))
        for sym_a in syms:
            if sy + row_step > y1 - int(6 * scale):
                remaining_cnt = len(syms) - syms.index(sym_a)
                draw.text((x0 + int(10 * scale), sy - 2), f"+ {remaining_cnt} more symbols (see INDEX)", fill=TEXT_MUTED, font=f_small)
                break
            sb_bg = BADGE_BG_YELLOW if sym_a.priority == PriorityTier.VERBATIM.value else BADGE_BG_CYAN
            sb_fg = BADGE_TEXT_DARK if sym_a.priority == PriorityTier.VERBATIM.value else TEXT_WHITE
            draw.rectangle([x0 + int(8 * scale), sy, x0 + int(44 * scale), sy + int(15 * scale)], fill=sb_bg)
            draw.text((x0 + int(12 * scale), sy + 1), sym_a.short_id, fill=sb_fg, font=f_small)
            lbl = f"{sym_a.qualified_name} L{sym_a.line_start}-{sym_a.line_end}"
            draw.text((x0 + int(50 * scale), sy), _truncate(lbl, max_sym_chars), fill=TEXT_WHITE, font=f_sym)
            symbol_boxes[sym_a.short_id] = [x0 + int(8 * scale), sy, card_w - int(16 * scale), int(17 * scale)]
            sy += row_step

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, format="PNG", optimize=True)
    return {
        "path": str(output_path),
        "width": width,
        "height": height,
        "module_bboxes": module_bboxes_out,
        "symbol_bboxes": symbol_boxes,
    }
