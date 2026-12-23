"""Blueprint Master Architecture Flowchart Map Renderer (v2).

Upgrades over v1:
- Zero missing-glyph boxes: pure ASCII + crisp vector arrows/checkmarks/pills.
- Architectural salience ranking inside every card: public classes & key
  functions surface first instead of private regex constants.
- Smart common-directory prefix stripping so full filenames never truncate.
- Edge labels drawn on dark-blue pill chips in column gutters above arrows
  (never clipped behind neighboring cards).
- Visual MODIFIED badge for files edited since parent_snapshot_id.
"""

from __future__ import annotations

import math
import os
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .analyzer import CodebaseGraph, symbol_salience
from .priority import ModulePriorityPlan
from .schema import AnchorRecord, PriorityTier

BLUEPRINT_BG = "#083090"
BLUEPRINT_GRID = "#1140AB"
BLUEPRINT_GRID_MAJOR = "#1950C8"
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
TEXT_GREEN = "#7CF29C"
TEXT_CORAL = "#FF8FA3"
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
    return text[: max(1, max_chars - 2)] + ".."


def _common_dir_prefix(paths: list[str]) -> str:
    if len(paths) < 2:
        return ""
    dirs = [p.rsplit("/", 1)[0] if "/" in p else "" for p in paths]
    if not all(dirs):
        return ""
    common = os.path.commonpath(dirs).replace("\\", "/")
    return (common + "/") if common and common != "." else ""


def _topological_layers(
    active_rels: list[str],
    graph: CodebaseGraph,
    plans: dict[str, ModulePriorityPlan],
) -> list[list[str]]:
    active_set = set(active_rels)
    indeg: dict[str, int] = {r: 0 for r in active_rels}
    adj: dict[str, list[str]] = defaultdict(list)

    for e in graph.edges:
        if e.source in active_set and e.target in active_set and e.source != e.target:
            if e.target not in adj[e.source]:
                adj[e.source].append(e.target)
                indeg[e.target] += 1

    layer_idx: dict[str, int] = {}
    remaining = set(active_rels)
    q = deque(sorted([r for r in active_rels if indeg[r] == 0], key=lambda r: (-plans[r].score, r)))
    while remaining:
        if not q:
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
    """Render blueprint master_map.png and return node + symbol pixel bounding boxes."""
    img = Image.new("RGB", (width, height), BLUEPRINT_BG)
    draw = ImageDraw.Draw(img)

    # Blueprint grid
    step = 28
    for x in range(0, width, step):
        col = BLUEPRINT_GRID_MAJOR if (x % (step * 4) == 0) else BLUEPRINT_GRID
        draw.line([(x, 0), (x, height)], fill=col, width=1)
    for y in range(0, height, step):
        col = BLUEPRINT_GRID_MAJOR if (y % (step * 4) == 0) else BLUEPRINT_GRID
        draw.line([(0, y), (width, y)], fill=col, width=1)

    # Registration crosshairs
    for cx, cy in ((20, 20), (width - 20, 20), (20, height - 20), (width - 20, height - 20)):
        draw.line([(cx - 8, cy), (cx + 8, cy)], fill=TEXT_WHITE, width=2)
        draw.line([(cx, cy - 8), (cx, cy + 8)], fill=TEXT_WHITE, width=2)

    scale = width / 1568.0
    f_title = _load_font(max(18, int(23 * scale)), bold=True, sans=True)
    f_sub = _load_font(max(12, int(14 * scale)), bold=False, sans=True)
    f_card_hdr = _load_font(max(13, int(15 * scale)), bold=True, sans=False)
    f_sym = _load_font(max(11, int(12.5 * scale)), bold=False, sans=False)
    f_badge = _load_font(max(10, int(11.5 * scale)), bold=True, sans=False)
    f_small = _load_font(max(10, int(11 * scale)), bold=False, sans=True)

    active_rels = [r for r, p in plans.items() if p.effective_tier != PriorityTier.DROP]
    common_prefix = _common_dir_prefix(active_rels)
    modified_set = set(control_plane.get("modified_since_parent", []))

    # Top Header Banner
    pad = int(30 * scale)
    banner_h = int(98 * scale)
    draw.rectangle(
        [pad, int(16 * scale), width - pad, int(16 * scale) + banner_h],
        fill="#06226B",
        outline=TEXT_WHITE,
        width=2,
    )
    gen = control_plane.get("generation", 1)
    snap_id = control_plane.get("snapshot_id", "snap")
    parent_id = control_plane.get("parent_snapshot_id")
    lineage = f"GEN {gen} ({snap_id})" + (f" <- {parent_id}" if parent_id else " | ROOT")
    prefix_note = f"  |  ROOT: {common_prefix}" if common_prefix else ""
    draw.text((pad + int(16 * scale), int(24 * scale)), f"GLANCESLICE ARCHITECTURE MAP  |  {lineage}{prefix_note}", fill=TEXT_YELLOW, font=f_title)
    obj = _truncate(str(control_plane.get("objective", "")), int(128 * scale))
    draw.text((pad + int(16 * scale), int(56 * scale)), f"OBJECTIVE: {obj}", fill=TEXT_WHITE, font=f_sub)

    # Legend with vector symbols (zero missing glyphs) + Security redaction badge
    legend_y = int(84 * scale)
    lx = pad + int(16 * scale)
    for col, lbl in (
        (BORDER_VERBATIM, "VERBATIM (Active Exact)"),
        (BORDER_CRISP, "CRISP (High-Res / Auto-Promoted)"),
        (BORDER_GLANCE, "GLANCE (Skeleton + Map)"),
        (TEXT_GREEN, "[MOD] Edited Since Parent"),
    ):
        draw.rectangle([lx, legend_y + 2, lx + int(12 * scale), legend_y + int(12 * scale)], fill=col)
        draw.text((lx + int(17 * scale), legend_y), lbl, fill=TEXT_MUTED, font=f_small)
        lx += int((len(lbl) * 6.8 + 30) * scale)

    for col, lbl in ((ARROW_CALL, "Call"), (ARROW_IMPORT, "Import"), (ARROW_INHERIT, "Inherit")):
        y_mid = legend_y + int(7 * scale)
        draw.line([(lx, y_mid), (lx + int(20 * scale), y_mid)], fill=col, width=2)
        draw.polygon([(lx + int(22 * scale), y_mid), (lx + int(15 * scale), y_mid - 4), (lx + int(15 * scale), y_mid + 4)], fill=col)
        draw.text((lx + int(27 * scale), legend_y), lbl, fill=TEXT_MUTED, font=f_small)
        lx += int((len(lbl) * 6.8 + 42) * scale)

    sec = control_plane.get("security") or {}
    if sec.get("secrets_redacted") or sec.get("blocked_sensitive_files"):
        s_txt = f"SEC: {sec.get('secrets_redacted', 0)} redacted | {len(sec.get('blocked_sensitive_files', []))} blocked"
        sw = int(len(s_txt) * 6.4 * scale) + int(14 * scale)
        draw.rectangle([width - pad - sw - int(10 * scale), int(26 * scale), width - pad - int(10 * scale), int(48 * scale)], fill="#7F1D1D", outline="#FCA5A5", width=1)
        draw.text((width - pad - sw - int(4 * scale), int(30 * scale)), s_txt, fill="#FEF2F2", font=f_small)

    # Bottom Control & Timeline Strip
    footer_h = int(126 * scale)
    footer_y0 = height - footer_h - int(16 * scale)
    draw.rectangle(
        [pad, footer_y0, width - pad, height - int(16 * scale)],
        fill="#06226B",
        outline=BORDER_CRISP,
        width=2,
    )
    draw.text(
        (pad + int(14 * scale), footer_y0 + int(7 * scale)),
        "SESSION CONTROL & HISTORY TIMELINE  (Use glanceslice_expand / glanceslice_search for any S-ID, F-ID, or H-ID)",
        fill=TEXT_YELLOW,
        font=f_badge,
    )
    mid_x = width // 2
    draw.line([(mid_x, footer_y0 + int(26 * scale)), (mid_x, height - int(22 * scale))], fill=BLUEPRINT_GRID_MAJOR, width=1)

    decisions = control_plane.get("decisions", [])[:3]
    blockers = control_plane.get("open_blockers", [])[:2]
    fy = footer_y0 + int(29 * scale)
    for d in decisions:
        draw.rectangle([pad + int(14 * scale), fy + 2, pad + int(34 * scale), fy + int(14 * scale)], fill="#146B43")
        draw.text((pad + int(17 * scale), fy + 1), "OK", fill=TEXT_WHITE, font=f_small)
        draw.text((pad + int(40 * scale), fy + 1), _truncate(d, 74), fill=TEXT_WHITE, font=f_small)
        fy += int(17 * scale)
    for b in blockers:
        draw.rectangle([pad + int(14 * scale), fy + 2, pad + int(34 * scale), fy + int(14 * scale)], fill="#B45309")
        draw.text((pad + int(21 * scale), fy + 1), "!", fill=TEXT_YELLOW, font=f_small)
        draw.text((pad + int(40 * scale), fy + 1), _truncate(f"BLOCKER: {b}", 74), fill=TEXT_YELLOW, font=f_small)
        fy += int(17 * scale)

    hist_anchors = [a for a in anchors if a.kind == "history"][:5]
    hy = footer_y0 + int(29 * scale)
    for ha in hist_anchors:
        draw.rectangle([mid_x + int(12 * scale), hy, mid_x + int(50 * scale), hy + int(15 * scale)], fill=BADGE_BG_CYAN)
        draw.text((mid_x + int(16 * scale), hy + 1), ha.short_id, fill=TEXT_WHITE, font=f_small)
        draw.text((mid_x + int(56 * scale), hy + 1), _truncate(f"{ha.qualified_name} ({ha.text_tokens}t)", 66), fill=TEXT_MUTED, font=f_small)
        hy += int(18 * scale)
    if not hist_anchors:
        draw.text((mid_x + int(14 * scale), hy), "No separate prose/log history blocks in this snapshot.", fill=TEXT_MUTED, font=f_small)

    # Graph Canvas Area
    graph_y0 = int(16 * scale) + banner_h + int(18 * scale)
    graph_y1 = footer_y0 - int(16 * scale)
    graph_h = max(200, graph_y1 - graph_y0)

    # Smart Large-Repo Directory Clustering (>18 active modules): never silently drop files!
    if len(active_rels) > 18:
        clusters: dict[str, list[str]] = defaultdict(list)
        for r in active_rels:
            grp = r.split("/", 1)[0] if "/" in r else "(root)"
            clusters[grp].append(r)
        grp_names = sorted(clusters, key=lambda g: (-max(plans[r].score for r in clusters[g]), g))
        cols_c = min(4, max(2, int(math.ceil(math.sqrt(len(grp_names))))))
        rows_c = int(math.ceil(len(grp_names) / cols_c))
        gap_x, gap_y = int(28 * scale), int(22 * scale)
        cw = int((width - 2 * pad - (cols_c - 1) * gap_x) / cols_c)
        ch = max(int(110 * scale), int((graph_h - (rows_c - 1) * gap_y) / max(1, rows_c)))
        c_boxes: dict[str, tuple[int, int, int, int]] = {}
        module_bboxes_out: dict[str, list[int]] = {}
        symbol_boxes: dict[str, list[int]] = {}
        file_anchor_by_rel = {a.path: a for a in anchors if a.kind == "file"}

        for idx_g, gname in enumerate(grp_names):
            cc = idx_g % cols_c
            rr = idx_g // cols_c
            x0 = pad + cc * (cw + gap_x)
            y0 = graph_y0 + rr * (ch + gap_y)
            c_boxes[gname] = (x0, y0, x0 + cw, y0 + ch)

        # Bundled cross-cluster edges with count labels
        bundle_counts: dict[tuple[str, str], int] = defaultdict(int)
        for e in graph.edges:
            if e.source in active_rels and e.target in active_rels:
                sg = e.source.split("/", 1)[0] if "/" in e.source else "(root)"
                tg = e.target.split("/", 1)[0] if "/" in e.target else "(root)"
                if sg != tg:
                    bundle_counts[(sg, tg)] += 1
        for (sg, tg), cnt in bundle_counts.items():
            sx0, sy0, sx1, sy1 = c_boxes[sg]
            tx0, ty0, tx1, ty1 = c_boxes[tg]
            p1 = ((sx0 + sx1) // 2, (sy0 + sy1) // 2)
            p2 = ((tx0 + tx1) // 2, (ty0 + ty1) // 2)
            draw.line([p1, p2], fill=ARROW_IMPORT, width=min(5, 1 + cnt // 2))

        for gname in grp_names:
            x0, y0, x1, y1 = c_boxes[gname]
            members = sorted(clusters[gname], key=lambda r: (-plans[r].score, r))
            best_tier = max((plans[r].effective_tier for r in members), key=lambda t: {PriorityTier.VERBATIM: 3, PriorityTier.CRISP: 2, PriorityTier.GLANCE: 1, PriorityTier.DROP: 0}[t])
            border = BORDER_VERBATIM if best_tier == PriorityTier.VERBATIM else (BORDER_CRISP if best_tier == PriorityTier.CRISP else BORDER_GLANCE)
            total_tok = sum(graph.modules[r].text_tokens for r in members)
            draw.rectangle([x0, y0, x1, y1], fill=CARD_BG_CRISP, outline=border, width=2)
            draw.rectangle([x0, y0, x1, y0 + int(28 * scale)], fill="#071E59", outline=border, width=1)
            draw.text((x0 + int(8 * scale), y0 + 6), _truncate(f"CLUSTER: {gname}/ ({len(members)} files, {total_tok}t)", 42), fill=TEXT_YELLOW if best_tier == PriorityTier.VERBATIM else TEXT_WHITE, font=f_card_hdr)
            fy_m = y0 + int(34 * scale)
            for mrel in members:
                if fy_m + int(17 * scale) > y1 - 4:
                    draw.text((x0 + int(8 * scale), fy_m), f"+ {len(members) - members.index(mrel)} more files (all in INDEX)", fill=TEXT_MUTED, font=f_small)
                    break
                fa = file_anchor_by_rel.get(mrel)
                fid = fa.short_id if fa else "F?"
                m_tier = plans[mrel].effective_tier
                m_col = TEXT_YELLOW if m_tier == PriorityTier.VERBATIM else (TEXT_CYAN if m_tier == PriorityTier.CRISP else TEXT_MUTED)
                draw.text((x0 + int(8 * scale), fy_m), _truncate(f"{fid} {Path(mrel).name} [{m_tier.value[0]}] {graph.modules[mrel].text_tokens}t", 44), fill=m_col, font=f_sym)
                module_bboxes_out[mrel] = [x0, fy_m, x1 - x0, int(16 * scale)]
                if fa:
                    symbol_boxes[fid] = [x0 + int(6 * scale), fy_m, x1 - x0 - int(12 * scale), int(16 * scale)]
                fy_m += int(17 * scale)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(output_path, format="PNG", optimize=True)
        return {
            "path": str(output_path),
            "width": width,
            "height": height,
            "mode": "clustered",
            "cluster_count": len(grp_names),
            "common_prefix": common_prefix,
            "module_bboxes": module_bboxes_out,
            "symbol_bboxes": symbol_boxes,
        }

    layers = _topological_layers(active_rels, graph, plans) if active_rels else []
    num_cols = max(1, len(layers))
    col_gap = int(52 * scale)
    row_gap = int(16 * scale)
    usable_w = width - 2 * pad - (num_cols - 1) * col_gap
    card_w = max(int(240 * scale), int(usable_w / num_cols))

    # Build lookup for symbol salience ranking
    file_anchor_by_rel: dict[str, AnchorRecord] = {a.path: a for a in anchors if a.kind == "file"}
    sym_info_by_key = {
        (rel, s.qualified_name): s
        for rel, mod in graph.modules.items()
        for s in mod.symbols
    }
    sym_anchors_by_rel: dict[str, list[AnchorRecord]] = defaultdict(list)
    for a in anchors:
        if a.kind == "symbol":
            sym_anchors_by_rel[a.path].append(a)

    # Sort each module's symbols by architectural salience!
    for rel, syms in sym_anchors_by_rel.items():
        syms.sort(
            key=lambda a: (
                1 if a.priority == PriorityTier.VERBATIM.value else 0,
                symbol_salience(sym_info_by_key[(rel, a.qualified_name)])
                if (rel, a.qualified_name) in sym_info_by_key
                else (0, 0, 0, 0),
                -a.line_start,
            ),
            reverse=True,
        )

    node_boxes: dict[str, tuple[int, int, int, int]] = {}
    symbol_boxes: dict[str, list[int]] = {}
    for col_idx, col_rels in enumerate(layers):
        visible_rels = col_rels[:6]
        n_vis = max(1, len(visible_rels))
        card_h = min(int(268 * scale), max(int(92 * scale), int((graph_h - (n_vis - 1) * row_gap) / n_vis)))
        total_col_h = n_vis * card_h + (n_vis - 1) * row_gap
        start_y = graph_y0 + max(0, (graph_h - total_col_h) // 2)
        x0 = pad + col_idx * (card_w + col_gap)
        for r_idx, rel in enumerate(visible_rels):
            y0 = start_y + r_idx * (card_h + row_gap)
            node_boxes[rel] = (x0, y0, x0 + card_w, y0 + card_h)

    # Collect & draw dependency edges (lines first, pill labels AFTER cards so nothing gets clipped)
    edge_labels_to_draw: list[tuple[int, int, str, str]] = []
    edge_pairs_drawn: set[tuple[str, str]] = set()
    gutter_slot_counter: dict[int, int] = defaultdict(int)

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

        if sx1 < tx0:
            p1 = (sx1, (sy0 + sy1) // 2)
            p2 = (tx0, (ty0 + ty1) // 2)
            mid_x_e = (p1[0] + p2[0]) // 2
            slot = gutter_slot_counter[mid_x_e // 40]
            gutter_slot_counter[mid_x_e // 40] += 1
            jx = mid_x_e + ((slot % 3) - 1) * int(6 * scale)
            pts = [p1, (jx, p1[1]), (jx, p2[1]), p2]
            lbl_xy = (jx, (p1[1] + p2[1]) // 2)
        elif tx1 < sx0:
            p1 = (sx0, sy0 + int(16 * scale))
            p2 = (tx1, ty0 + int(16 * scale))
            mid_x_e = (p1[0] + p2[0]) // 2
            pts = [p1, (mid_x_e, p1[1] - int(10 * scale)), (mid_x_e, p2[1] - int(10 * scale)), p2]
            lbl_xy = (mid_x_e, p1[1] - int(16 * scale))
        else:
            gx = sx1 + int(18 * scale)
            p1 = (sx1, (sy0 + sy1) // 2)
            p2 = (tx1, (ty0 + ty1) // 2)
            pts = [p1, (gx, p1[1]), (gx, p2[1]), p2]
            lbl_xy = (gx, (p1[1] + p2[1]) // 2)

        draw.line(pts, fill=edge_col, width=2)
        ex, ey = pts[-1]
        px, py = pts[-2]
        ang = math.atan2(ey - py, ex - px)
        ah = int(9 * scale)
        left_pt = (ex - ah * math.cos(ang - 0.45), ey - ah * math.sin(ang - 0.45))
        right_pt = (ex - ah * math.cos(ang + 0.45), ey - ah * math.sin(ang + 0.45))
        draw.polygon([(ex, ey), left_pt, right_pt], fill=edge_col)

        # Only place pill label if edge connects adjacent columns (never float pills over middle cards)
        is_adjacent_gutter = (sx1 < tx0) and ((tx0 - sx1) <= col_gap + int(16 * scale))
        if e.label and is_adjacent_gutter:
            edge_labels_to_draw.append((lbl_xy[0], lbl_xy[1], _truncate(e.label, 11), edge_col))

    # Draw module cards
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

        hdr_h = int(28 * scale)
        draw.rectangle([x0, y0, x1, y0 + hdr_h], fill="#071E59", outline=border, width=1)
        f_anc = file_anchor_by_rel.get(rel)
        f_badge_txt = f_anc.short_id if f_anc else "F?"
        badge_w = int(38 * scale)
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + badge_w, y0 + hdr_h - 4], fill=tag_bg)
        draw.text((x0 + 8, y0 + 6), f_badge_txt, fill=tag_fg, font=f_badge)

        display_name = rel[len(common_prefix) :] if (common_prefix and rel.startswith(common_prefix)) else rel
        max_title_chars = max(16, int((card_w - badge_w - int(74 * scale)) / (8.4 * scale)))
        draw.text((x0 + badge_w + int(9 * scale), y0 + 5), _truncate(display_name, max_title_chars), fill=TEXT_WHITE, font=f_card_hdr)
        meta_txt = f"{mod.text_tokens}t"
        draw.text((x1 - int(54 * scale), y0 + 7), meta_txt, fill=TEXT_YELLOW if tier == PriorityTier.VERBATIM else TEXT_MUTED, font=f_small)

        # Tier + auto-promoted + modified badges (ASCII safe!)
        tier_parts = [tier.value]
        if plan.auto_promoted:
            tier_parts.append("[AUTO-UP]")
        if rel in modified_set:
            tier_parts.append("[MOD]")
        tier_parts.append(f"{mod.line_count}L")
        draw.text((x0 + int(8 * scale), y0 + hdr_h + int(4 * scale)), " | ".join(tier_parts), fill=TEXT_GREEN if rel in modified_set else border, font=f_small)

        # Salience-ranked symbols inside card
        sy = y0 + hdr_h + int(22 * scale)
        row_step = int(19 * scale)
        syms = sym_anchors_by_rel.get(rel, [])
        max_sym_chars = max(16, int((card_w - int(66 * scale)) / (7.4 * scale)))
        for idx_s, sym_a in enumerate(syms):
            if sy + row_step > y1 - int(6 * scale):
                remaining_cnt = len(syms) - idx_s
                draw.text((x0 + int(10 * scale), sy - 1), f"+ {remaining_cnt} more (glanceslice_search)", fill=TEXT_MUTED, font=f_small)
                break
            sb_bg = BADGE_BG_YELLOW if sym_a.priority == PriorityTier.VERBATIM.value else BADGE_BG_CYAN
            sb_fg = BADGE_TEXT_DARK if sym_a.priority == PriorityTier.VERBATIM.value else TEXT_WHITE
            draw.rectangle([x0 + int(8 * scale), sy, x0 + int(46 * scale), sy + int(15 * scale)], fill=sb_bg)
            draw.text((x0 + int(11 * scale), sy + 1), sym_a.short_id, fill=sb_fg, font=f_small)
            lbl = f"{sym_a.qualified_name} L{sym_a.line_start}-{sym_a.line_end}"
            draw.text((x0 + int(52 * scale), sy), _truncate(lbl, max_sym_chars), fill=TEXT_WHITE, font=f_sym)
            symbol_boxes[sym_a.short_id] = [x0 + int(8 * scale), sy, card_w - int(16 * scale), int(17 * scale)]
            sy += row_step

    # Draw crisp pill chips for edge labels on top (never clipped behind cards!)
    placed_pills: list[tuple[int, int, int, int]] = []
    for lx, ly, txt, col in edge_labels_to_draw:
        pw = int(len(txt) * 6.5 * scale) + int(10 * scale)
        ph = int(14 * scale)
        px0, py0 = lx - pw // 2, ly - ph // 2
        # Nudge vertically if colliding with an earlier pill
        for _ in range(4):
            rect = (px0, py0, px0 + pw, py0 + ph)
            if any(not (rect[2] < o[0] or rect[0] > o[2] or rect[3] < o[1] or rect[1] > o[3]) for o in placed_pills):
                py0 += ph + 3
            else:
                break
        placed_pills.append((px0, py0, px0 + pw, py0 + ph))
        draw.rectangle([px0, py0, px0 + pw, py0 + ph], fill="#061E5C", outline=col, width=1)
        draw.text((px0 + 4, py0 + 1), txt, fill=col, font=f_small)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, format="PNG", optimize=True)
    return {
        "path": str(output_path),
        "width": width,
        "height": height,
        "common_prefix": common_prefix,
        "module_bboxes": module_bboxes_out,
        "symbol_bboxes": symbol_boxes,
    }
