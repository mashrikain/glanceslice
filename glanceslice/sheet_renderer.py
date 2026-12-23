"""Adaptive Ultra-Dense Multi-Chunk Visual Sheet Renderer (v2 Production).

Upgraded with empirically verified breakthroughs from density_lab + blind-vision OCR:
- Uses `dense_canvas.render_dense_page` (2-pass zero-clip, 9px Arial Narrow,
  1.12x line pitch, 2px colored pixel indent bars, hairline blank folding,
  inline sparse L# micro-anchors, hybrid_flow for JSON/chat/dicts/imports,
  0px wasted header bar, 98.5-99.6% edge-to-edge fill!).
- Uses `GlyphSafeFontChain` (fontTools cmap + global multi-script fallback)
  guaranteeing ZERO missing-glyph tofu boxes across Bengali, CJK, math, arrows,
  box-drawing, smart quotes, and emoji.
- Heterogeneous multi-chunk packing: seamlessly packs chat/history/logs/JSON
  AND multiple code files (full CRISP + AST-skeleton GLANCE) edge-to-edge on
  the SAME canvas instead of wasting half-empty separate pages!
- Exact zero-resample provider canvases (1288x952 Claude, 1024x768 OpenAI Tile,
  1536x1024 OpenAI Patch / Gemini crisp default) — avoiding the 4K/8K host
  downscale trap measured at 0-35% blind OCR.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .analyzer import ModuleInfo, extract_skeleton_lines
from .compactors_structured import coalesce_python_imports, fold_json_text, fold_logs, fold_repeated_lines
from .dense_canvas import RenderConfig, StreamChunk, render_dense_page
from .schema import AnchorRecord, HistoryItem, PriorityTier, ProviderProfile
from .tokens import count_text_tokens, estimate_image_tokens


def _pre_fold_chunk(ch: StreamChunk) -> tuple[StreamChunk, int]:
    """Fold chunk ONCE before multi-page slicing so continuation cursors never drift!
    Returns (folded_chunk, original_raw_tokens)."""
    orig_tokens = count_text_tokens(ch.text)
    if ch.kind == "log":
        folded = fold_logs(ch.text)
        if folded.exact_roundtrip_ok and folded.template_map:
            return (
                StreamChunk(ch.chunk_id, ch.kind, f"{ch.label} [T:{len(folded.template_map)}]", ch.language, folded.folded_text, ch.start_line),
                orig_tokens,
            )
        rep = fold_repeated_lines(ch.text)
        if rep != ch.text:
            return StreamChunk(ch.chunk_id, ch.kind, ch.label, ch.language, rep, ch.start_line), orig_tokens
    elif ch.kind == "json" or ch.language == "json":
        fj, ok = fold_json_text(ch.text)
        if ok:
            return StreamChunk(ch.chunk_id, ch.kind, f"{ch.label} [TSV]", ch.language, fj, ch.start_line), orig_tokens
    elif ch.language == "python":
        ci = coalesce_python_imports(ch.text)
        if ci != ch.text:
            return StreamChunk(ch.chunk_id, ch.kind, ch.label, ch.language, ci, ch.start_line), orig_tokens
    return ch, orig_tokens


def _module_to_stream_chunk(mod: ModuleInfo, tier: PriorityTier, file_short_id: str) -> StreamChunk:
    """Convert a ModuleInfo into a heterogeneous StreamChunk (skeleton for huge GLANCE)."""
    if tier == PriorityTier.GLANCE and mod.line_count > 220:
        sel = extract_skeleton_lines(mod, max_lines=160)
        lines: list[str] = []
        prev = 0
        for ln_no, txt in sel:
            if prev and ln_no > prev + 1:
                lines.append(f"# ..{ln_no - prev - 1}L..")
            lines.append(txt)
            prev = ln_no
        return StreamChunk(
            chunk_id=file_short_id or "F?",
            kind="code",
            label=f"{Path(mod.rel_path).name} [SKEL {mod.line_count}L]",
            language=mod.language,
            text="\n".join(lines),
            start_line=1,
        )

    if mod.line_count > 550:
        sel = extract_skeleton_lines(mod, max_lines=220)
        lines = []
        prev = 0
        for ln_no, txt in sel:
            if prev and ln_no > prev + 1:
                lines.append(f"# ..{ln_no - prev - 1}L..")
            lines.append(txt)
            prev = ln_no
        return StreamChunk(
            chunk_id=file_short_id or "F?",
            kind="code",
            label=f"{Path(mod.rel_path).name} [SKEL {mod.line_count}L]",
            language=mod.language,
            text="\n".join(lines),
            start_line=1,
        )

    kind = "json" if mod.language == "json" else "code"
    return StreamChunk(
        chunk_id=file_short_id or "F?",
        kind=kind,
        label=f"{Path(mod.rel_path).name} ({mod.line_count}L)",
        language=mod.language,
        text=mod.raw_text,
        start_line=1,
    )


def _history_to_stream_chunk(item: HistoryItem, anchor: AnchorRecord) -> StreamChunk:
    kind = "log" if item.kind in {"log", "error", "tool_output"} else "chat"
    return StreamChunk(
        chunk_id=anchor.short_id,
        kind=kind,
        label=f"{item.title[:34]}",
        language="text",
        text=item.content,
        start_line=1,
    )


def _select_verified_sheet_config(
    name: str,
    canvas_width: int,
    canvas_height: int,
    provider_profile: ProviderProfile,
) -> RenderConfig:
    """Select empirically OCR-verified 9px/10px zero-clip packing config per provider."""
    if provider_profile == ProviderProfile.OPENAI:
        return RenderConfig(
            name=name,
            width=1024,
            height=768,
            font_family="arial_narrow",
            font_px=10,
            line_pitch=1.15,
            columns=2,
            margin_px=3,
            col_gap_px=7,
            header_px=0,
            indent_mode="bars",
            indent_bar_px=1,
            blank_mode="hairline",
            gutter_mode="inline",
            flow_mode="hybrid_flow",
            theme="light_zebra",
            show_chunk_tint=True,
            render_mode="native",
            provider_profile=provider_profile,
            rainbow_brackets=True,
            distinct_digits=True,
            foveated=True,
            structured_fold=True,
        )
    if provider_profile == ProviderProfile.OPENAI_PATCH:
        return RenderConfig(
            name=name,
            width=1536,
            height=1024,
            font_family="arial_narrow",
            font_px=11,
            line_pitch=1.16,
            columns=3,
            margin_px=4,
            col_gap_px=8,
            header_px=0,
            indent_mode="bars",
            indent_bar_px=1,
            blank_mode="hairline",
            gutter_mode="inline",
            flow_mode="hybrid_flow",
            theme="light_zebra",
            show_chunk_tint=True,
            render_mode="native",
            provider_profile=provider_profile,
            rainbow_brackets=True,
            distinct_digits=True,
            foveated=True,
            structured_fold=True,
        )
    if provider_profile == ProviderProfile.CLAUDE_HIGH:
        return RenderConfig(
            name=name,
            width=2576,
            height=1456,
            font_family="arial_narrow",
            font_px=12,
            line_pitch=1.18,
            columns=4,
            margin_px=4,
            col_gap_px=10,
            header_px=0,
            indent_mode="bars",
            indent_bar_px=1,
            blank_mode="hairline",
            gutter_mode="inline",
            flow_mode="hybrid_flow",
            theme="light_zebra",
            show_chunk_tint=True,
            render_mode="native",
            provider_profile=provider_profile,
            rainbow_brackets=True,
            distinct_digits=True,
            foveated=True,
            structured_fold=True,
        )
    if provider_profile == ProviderProfile.GEMINI:
        return RenderConfig(
            name=name,
            width=1920,
            height=1280,
            font_family="arial_narrow",
            font_px=11,
            line_pitch=1.16,
            columns=4,
            margin_px=4,
            col_gap_px=8,
            header_px=0,
            indent_mode="bars",
            indent_bar_px=1,
            blank_mode="hairline",
            gutter_mode="inline",
            flow_mode="hybrid_flow",
            theme="light_zebra",
            show_chunk_tint=True,
            render_mode="native",
            provider_profile=provider_profile,
            rainbow_brackets=True,
            distinct_digits=True,
            foveated=True,
            structured_fold=True,
        )
    # Claude Standard / AUTO: 1288x952 exact zero-resample, clean 1px subtle guides, crisp 10px Arial Narrow
    return RenderConfig(
        name=name,
        width=canvas_width,
        height=canvas_height,
        font_family="arial_narrow",
        font_px=10,
        line_pitch=1.15,
        columns=3,
        margin_px=3,
        col_gap_px=7,
        header_px=0,
        indent_mode="bars",
        indent_bar_px=1,
        blank_mode="hairline",
        gutter_mode="inline",
        flow_mode="hybrid_flow",
        theme="light_zebra",
        show_chunk_tint=True,
        render_mode="native",
        provider_profile=provider_profile,
        rainbow_brackets=True,
        distinct_digits=True,
        foveated=True,
        structured_fold=True,
    )


def render_adaptive_sheets(
    out_dir: Path,
    code_modules: list[tuple[ModuleInfo, PriorityTier, list[AnchorRecord]]],
    history_entries: list[tuple[HistoryItem, AnchorRecord]],
    canvas_width: int,
    canvas_height: int,
    max_sheet_pages: int = 3,
    provider_profile: ProviderProfile = ProviderProfile.AUTO,
    file_short_ids: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[HistoryItem, AnchorRecord]]]:
    """Pack ALL eligible history + logs + code chunks seamlessly edge-to-edge across minimal sheets.

    Applies the break-even economics gate on TOTAL combined visual payload so
    we never burn a 1,564-token image for tiny content, and packs mixed chunks
    (chat + logs + JSON + full short files + skeletons) into EVERY pixel of
    each sheet instead of wasting half-empty separate pages.
    """
    rendered: list[dict[str, Any]] = []
    inlined_history: list[tuple[HistoryItem, AnchorRecord]] = []
    if max_sheet_pages <= 0:
        return rendered, list(history_entries)

    one_page_cost = estimate_image_tokens(canvas_width, canvas_height, provider_profile)
    code_raw_tokens = sum(m.text_tokens for m, _, _ in code_modules)
    hist_raw_tokens = sum(a.text_tokens for _, a in history_entries)
    total_raw_tokens = code_raw_tokens + hist_raw_tokens

    # If the combined payload doesn't justify even 1 image, keep history inline!
    if total_raw_tokens < int(one_page_cost * 1.4):
        return [], list(history_entries)

    # Build unified heterogeneous stream: history/logs first (most often non-AST!), then CRISP/GLANCE code
    stream: list[StreamChunk] = []
    for item, anc in history_entries:
        stream.append(_history_to_stream_chunk(item, anc))

    for mod, tier, sym_anchors in code_modules:
        f_tag = file_short_ids.get(mod.rel_path) if file_short_ids else None
        if not f_tag:
            f_tag = Path(mod.rel_path).stem[:6].upper()
        stream.append(_module_to_stream_chunk(mod, tier, f_tag))

    # Pre-fold ONCE before slicing -> exact zero-drift line continuation across pages!
    folded_pairs = [_pre_fold_chunk(ch) for ch in stream]
    folded_stream = [pair[0] for pair in folded_pairs]
    chunk_orig_tokens = {pair[0].chunk_id: pair[1] for pair in folded_pairs}
    chunk_by_id = {ch.chunk_id: ch for ch in folded_stream}
    remaining_chunks = list(folded_stream)

    for page_idx in range(1, max_sheet_pages + 1):
        if not remaining_chunks:
            break
        cfg = _select_verified_sheet_config(
            name=f"packed_sheet_{page_idx:02d}",
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            provider_profile=provider_profile,
        )
        # Chunks are already folded above -> disable double-folding inside render_dense_page
        from dataclasses import replace as _dc_replace
        cfg = _dc_replace(cfg, structured_fold=False)
        out_path = out_dir / f"packed_sheet_{page_idx:02d}.png"
        meta = render_dense_page(remaining_chunks, cfg, output_path=out_path)
        meta["original_tokens_in_first_pass_chunks"] = sum(
            chunk_orig_tokens.get(ch.chunk_id, 0) for ch in remaining_chunks[: max(1, meta["chunks_completed"])]
        )
        rendered.append(meta)

        cont = meta.get("continuation_plan") or []
        if not cont:
            break
        next_remaining: list[StreamChunk] = []
        for entry in cont:
            orig = chunk_by_id.get(entry["chunk_id"])
            if orig is None:
                continue
            resume_ln = int(entry["resume_line"])
            if resume_ln <= orig.start_line:
                next_remaining.append(orig)
            else:
                all_lines = orig.text.splitlines()
                offset = resume_ln - orig.start_line
                sliced_text = "\n".join(all_lines[offset:])
                if sliced_text.strip():
                    next_remaining.append(
                        StreamChunk(
                            chunk_id=orig.chunk_id,
                            kind=orig.kind,
                            label=f"{orig.label} (cont L{resume_ln}+)",
                            language=orig.language,
                            text=sliced_text,
                            start_line=resume_ln,
                        )
                    )
        remaining_chunks = next_remaining

    return rendered, inlined_history
