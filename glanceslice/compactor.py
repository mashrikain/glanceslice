"""Core Three-Plane Compactor & Multi-Generation Recompaction Orchestrator.

Compaction #1:
  Analyzes codebase -> propagates agent priorities over dependency graph ->
  stores lossless blobs & short-ID anchors (Plane C) -> pins VERBATIM spans ->
  renders single Blueprint Flowchart Map + provider-tuned Detail Sheets (Plane B) ->
  emits compact Control Plane + Routing Manifest (Plane A).

Compaction #2 / #3 / #N (parent_snapshot_id set):
  NEVER re-compresses previous PNGs (zero image-of-image degradation).
  Re-hydrates lossless parent ground truth from Plane C, re-hashes live disk
  files to detect edits, merges new decisions/citations/history, auto-routes
  what stays verbatim vs fresh Generation-1 visual sheets, and redraws the
  Master Architecture Flowchart Map with updated lineage.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any

from .analyzer import (
    CodebaseGraph,
    analyze_files,
    discover_workspace_files,
    normalize_rel_path,
    sha256_text,
    slice_lines_with_bytes,
)
from .anchor_store import AnchorStore
from .map_renderer import render_master_flowchart
from .priority import ModulePriorityPlan, compute_priority_plan
from .schema import (
    AnchorRecord,
    CompactionRequest,
    FileDirective,
    HistoryItem,
    PriorityTier,
)
from .sheet_renderer import render_adaptive_sheets
from .tokens import count_text_tokens, estimate_all_providers, estimate_image_tokens, get_canvas_spec


def _make_snapshot_id(generation: int, seed_text: str) -> str:
    h = hashlib.sha256(seed_text.encode("utf-8")).hexdigest()[:8]
    return f"snap_g{generation}_{h}"


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for x in items:
        k = x.strip()
        if k and k not in seen:
            seen.add(k)
            out.append(x)
    return out


class GlanceSliceCompactor:
    def __init__(self, store_root: str | Path) -> None:
        self.store = AnchorStore(store_root)

    def compact(self, request: CompactionRequest) -> dict[str, Any]:
        workspace_root = Path(request.workspace_root).resolve()
        generation = 1
        parent_manifest: dict[str, Any] | None = None
        modified_since_parent: list[str] = []

        # --- Multi-Generation Merge (Compaction #2, #3...) ---
        merged_decisions = list(request.decisions)
        merged_directives: list[FileDirective] = list(request.file_directives)
        merged_history: list[HistoryItem] = list(request.history_items)

        if request.parent_snapshot_id:
            parent_manifest = self.store.load_snapshot(request.parent_snapshot_id)
            generation = int(parent_manifest.get("generation", 1)) + 1

            # Carry forward settled decisions cleanly
            prev_decisions = parent_manifest.get("control_plane", {}).get("decisions", [])
            merged_decisions = _dedupe_preserve_order(list(prev_decisions) + merged_decisions)

            # Carry forward prior active files not explicitly overridden in the new request
            new_paths = {normalize_rel_path(workspace_root, d.path)[0] for d in merged_directives}
            for prev_mod in parent_manifest.get("modules", []):
                rel = prev_mod["rel_path"]
                if rel in new_paths:
                    continue
                live_p = workspace_root / rel
                if not live_p.exists():
                    continue
                live_sha = sha256_text(live_p.read_text(encoding="utf-8", errors="replace"))
                if live_sha != prev_mod["file_sha256"]:
                    modified_since_parent.append(rel)
                    # File was edited since parent compaction -> elevate automatically to CRISP
                    merged_directives.append(
                        FileDirective(
                            path=rel,
                            priority=PriorityTier.CRISP,
                            reason=f"Modified on disk since {request.parent_snapshot_id}",
                        )
                    )
                else:
                    # Unchanged older file decays gently to GLANCE unless newly cited
                    merged_directives.append(
                        FileDirective(
                            path=rel,
                            priority=PriorityTier.GLANCE,
                            reason=f"Carried from {request.parent_snapshot_id} (unchanged)",
                        )
                    )

            # Carry forward lossless prior history items (re-hydrated from Plane C blobs, never from PNGs!)
            seen_hist_titles = {h.title for h in merged_history}
            for prev_h in parent_manifest.get("history_records", []):
                if prev_h["title"] in seen_hist_titles:
                    continue
                blob_txt = self.store.get_blob(prev_h["blob_sha256"])
                if blob_txt is None:
                    continue
                merged_history.append(
                    HistoryItem(
                        item_id=prev_h["item_id"],
                        kind=prev_h["kind"],
                        title=prev_h["title"],
                        content=blob_txt,
                        priority=PriorityTier.GLANCE,
                        turn_index=int(prev_h.get("turn_index", 0)),
                    )
                )

        effective_req = CompactionRequest(
            workspace_root=str(workspace_root),
            objective=request.objective,
            current_state=request.current_state,
            decisions=merged_decisions,
            open_blockers=list(request.open_blockers),
            next_actions=list(request.next_actions),
            file_directives=merged_directives,
            explicit_citations=list(request.explicit_citations),
            history_items=merged_history,
            provider_profile=request.provider_profile,
            parent_snapshot_id=request.parent_snapshot_id,
            include_unlisted_workspace_files=request.include_unlisted_workspace_files,
            max_verbatim_tokens=request.max_verbatim_tokens,
            max_sheet_pages=request.max_sheet_pages,
        )

        # Collect candidate files
        target_files: list[Path] = []
        seen_paths: set[Path] = set()

        def _add_path(p_str: str | Path) -> None:
            _, abs_p = normalize_rel_path(workspace_root, p_str)
            if abs_p.exists() and abs_p.is_file() and abs_p not in seen_paths:
                seen_paths.add(abs_p)
                target_files.append(abs_p)

        for d in effective_req.file_directives:
            _add_path(d.path)
        for c in effective_req.explicit_citations:
            _add_path(c.path)
        if effective_req.include_unlisted_workspace_files or not target_files:
            for p in discover_workspace_files(workspace_root):
                _add_path(p)

        # Static analysis + dependency graph + priority propagation
        graph: CodebaseGraph = analyze_files(workspace_root, target_files)
        plans: dict[str, ModulePriorityPlan] = compute_priority_plan(effective_req, graph)

        # Create deterministic snapshot directory
        created_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        seed = json.dumps(
            {
                "gen": generation,
                "parent": effective_req.parent_snapshot_id,
                "objective": effective_req.objective,
                "shas": {r: m.file_sha256 for r, m in sorted(graph.modules.items())},
                "ts": created_at,
            },
            sort_keys=True,
        )
        snapshot_id = _make_snapshot_id(generation, seed)
        snap_dir = self.store.snapshot_dir(snapshot_id)

        # --- Plane C: Persist lossless blobs & build Anchor Index ---
        anchors: list[AnchorRecord] = []
        file_counter = 0
        sym_counter = 0
        hist_counter = 0

        raw_code_tokens = 0
        for rel in sorted(graph.modules):
            mod = graph.modules[rel]
            plan = plans[rel]
            if plan.effective_tier == PriorityTier.DROP:
                continue
            raw_code_tokens += mod.text_tokens
            self.store.put_blob(mod.raw_text)

            file_counter += 1
            f_sid = f"F{file_counter:02d}"
            anchors.append(
                AnchorRecord(
                    short_id=f_sid,
                    anchor_id=f"file:sha256:{mod.file_sha256[:12]}:{rel}",
                    kind="file",
                    path=rel,
                    qualified_name=rel,
                    line_start=1,
                    line_end=max(1, mod.line_count),
                    byte_start=0,
                    byte_end=len(mod.raw_text.encode("utf-8")),
                    file_sha256=mod.file_sha256,
                    span_sha256=mod.file_sha256,
                    signature=f"{rel} ({mod.line_count} lines, {mod.language})",
                    priority=plan.effective_tier.value,
                    text_tokens=mod.text_tokens,
                )
            )

            for sym in mod.symbols:
                sym_counter += 1
                s_sid = f"S{sym_counter:02d}"
                sym_priority = plan.effective_tier.value
                if plan.focus_symbols and (
                    sym.short_name in plan.focus_symbols or sym.qualified_name in plan.focus_symbols
                ):
                    sym_priority = PriorityTier.VERBATIM.value
                anchors.append(
                    AnchorRecord(
                        short_id=s_sid,
                        anchor_id=f"code:sha256:{mod.file_sha256[:12]}:{rel}:{sym.qualified_name}",
                        kind="symbol",
                        path=rel,
                        qualified_name=sym.qualified_name,
                        line_start=sym.line_start,
                        line_end=sym.line_end,
                        byte_start=sym.byte_start,
                        byte_end=sym.byte_end,
                        file_sha256=mod.file_sha256,
                        span_sha256=sym.span_sha256,
                        signature=sym.signature,
                        priority=sym_priority,
                        text_tokens=sym.text_tokens,
                    )
                )

        # History records in Plane C
        raw_history_tokens = 0
        history_records_out: list[dict[str, Any]] = []
        visual_history_entries: list[tuple[HistoryItem, AnchorRecord]] = []
        verbatim_blocks: list[dict[str, Any]] = []
        verbatim_tokens_used = 0

        for h in effective_req.history_items:
            if h.priority == PriorityTier.DROP:
                continue
            htok = count_text_tokens(h.content)
            raw_history_tokens += htok
            h_sha = self.store.put_blob(h.content)
            hist_counter += 1
            h_sid = f"H{hist_counter:02d}"
            h_anchor = AnchorRecord(
                short_id=h_sid,
                anchor_id=f"hist:sha256:{h_sha[:12]}:{h.item_id}",
                kind="history",
                path=f"history/{h.item_id}",
                qualified_name=h.title,
                line_start=1,
                line_end=max(1, len(h.content.splitlines())),
                byte_start=0,
                byte_end=len(h.content.encode("utf-8")),
                file_sha256=h_sha,
                span_sha256=h_sha,
                signature=f"{h.kind}: {h.title}",
                priority=h.priority.value,
                text_tokens=htok,
            )
            anchors.append(h_anchor)
            history_records_out.append(
                {
                    "short_id": h_sid,
                    "item_id": h.item_id,
                    "kind": h.kind,
                    "title": h.title,
                    "priority": h.priority.value,
                    "turn_index": h.turn_index,
                    "blob_sha256": h_sha,
                    "text_tokens": htok,
                }
            )
            if h.priority == PriorityTier.VERBATIM and (verbatim_tokens_used + htok <= effective_req.max_verbatim_tokens):
                verbatim_blocks.append(
                    {
                        "source": h_sid,
                        "kind": "history",
                        "title": h.title,
                        "reason": "Verbatim history item",
                        "text_tokens": htok,
                        "content": h.content,
                    }
                )
                verbatim_tokens_used += htok
            else:
                visual_history_entries.append((h, h_anchor))

        # --- Pin Explicit Citations & VERBATIM Focus Symbols/Files into Active Verbatim Set ---
        # 1. Explicit agent line citations ALWAYS take top verbatim priority
        for cit in effective_req.explicit_citations:
            rel, _ = normalize_rel_path(workspace_root, cit.path)
            if rel not in graph.modules:
                continue
            mod = graph.modules[rel]
            snippet, _, _ = slice_lines_with_bytes(mod.raw_text, cit.start_line, cit.end_line)
            ctok = count_text_tokens(snippet)
            if verbatim_tokens_used + ctok <= effective_req.max_verbatim_tokens or not verbatim_blocks:
                verbatim_blocks.append(
                    {
                        "source": f"{rel}:{cit.start_line}-{cit.end_line}",
                        "kind": "citation",
                        "path": rel,
                        "line_start": cit.start_line,
                        "line_end": cit.end_line,
                        "reason": cit.reason or "Explicit agent citation",
                        "text_tokens": ctok,
                        "content": snippet,
                    }
                )
                verbatim_tokens_used += ctok

        # 2. Focus symbols or whole small VERBATIM files
        for rel in sorted(graph.modules):
            plan = plans[rel]
            if plan.effective_tier != PriorityTier.VERBATIM:
                continue
            mod = graph.modules[rel]
            if plan.focus_symbols:
                for sym in mod.symbols:
                    if sym.short_name in plan.focus_symbols or sym.qualified_name in plan.focus_symbols:
                        snippet, _, _ = slice_lines_with_bytes(mod.raw_text, sym.line_start, sym.line_end)
                        stok = count_text_tokens(snippet)
                        if verbatim_tokens_used + stok <= effective_req.max_verbatim_tokens:
                            verbatim_blocks.append(
                                {
                                    "source": f"{rel}:{sym.qualified_name}",
                                    "kind": "focus_symbol",
                                    "path": rel,
                                    "line_start": sym.line_start,
                                    "line_end": sym.line_end,
                                    "reason": plan.reason,
                                    "text_tokens": stok,
                                    "content": snippet,
                                }
                            )
                            verbatim_tokens_used += stok
            elif verbatim_tokens_used + mod.text_tokens <= effective_req.max_verbatim_tokens:
                verbatim_blocks.append(
                    {
                        "source": rel,
                        "kind": "verbatim_file",
                        "path": rel,
                        "line_start": 1,
                        "line_end": max(1, mod.line_count),
                        "reason": plan.reason,
                        "text_tokens": mod.text_tokens,
                        "content": mod.raw_text,
                    }
                )
                verbatim_tokens_used += mod.text_tokens

        # --- Plane A: Control Plane ---
        auto_promotions = [
            {"path": p.rel_path, "from": p.requested_tier.value, "to": p.effective_tier.value, "reason": p.reason}
            for p in plans.values()
            if p.auto_promoted
        ]
        control_plane: dict[str, Any] = {
            "snapshot_id": snapshot_id,
            "generation": generation,
            "parent_snapshot_id": effective_req.parent_snapshot_id,
            "objective": effective_req.objective,
            "current_state": effective_req.current_state,
            "decisions": effective_req.decisions,
            "open_blockers": effective_req.open_blockers,
            "next_actions": effective_req.next_actions,
            "auto_promotions": auto_promotions,
            "modified_since_parent": modified_since_parent,
        }

        # --- Plane B: Render Master Flowchart Map & Adaptive Visual Sheets ---
        canvas = get_canvas_spec(effective_req.provider_profile)
        master_map_path = snap_dir / "master_map.png"
        map_meta = render_master_flowchart(
            output_path=master_map_path,
            graph=graph,
            plans=plans,
            anchors=anchors,
            control_plane=control_plane,
            width=canvas.map_width,
            height=canvas.map_height,
        )

        # Attach map bboxes to symbol anchors
        for a in anchors:
            if a.short_id in map_meta["symbol_bboxes"]:
                a.bbox = map_meta["symbol_bboxes"][a.short_id]
                a.sheet_ref = "master_map.png"

        # Modules rendered onto visual sheets: CRISP + GLANCE (and any oversized VERBATIM file that didn't fit verbatim)
        verbatim_whole_files = {b["path"] for b in verbatim_blocks if b.get("kind") == "verbatim_file"}
        sym_anchors_by_rel: dict[str, list[AnchorRecord]] = {}
        for a in anchors:
            if a.kind == "symbol":
                sym_anchors_by_rel.setdefault(a.path, []).append(a)

        sheet_code_inputs = []
        for rel, plan in sorted(plans.items(), key=lambda kv: (-kv[1].score, kv[0])):
            if plan.effective_tier == PriorityTier.DROP:
                continue
            if rel in verbatim_whole_files:
                continue
            sheet_code_inputs.append((graph.modules[rel], plan.effective_tier, sym_anchors_by_rel.get(rel, [])))

        sheets = render_adaptive_sheets(
            out_dir=snap_dir / "sheets",
            code_modules=sheet_code_inputs,
            history_entries=visual_history_entries,
            canvas_width=canvas.width,
            canvas_height=canvas.height,
            max_sheet_pages=effective_req.max_sheet_pages,
        )

        # --- Exact Token Accounting ---
        compact_index_text = _format_compact_index(anchors)
        control_text = json.dumps(control_plane, ensure_ascii=False)
        control_tokens = count_text_tokens(control_text)
        index_tokens = count_text_tokens(compact_index_text)

        all_images: list[tuple[int, int]] = [(map_meta["width"], map_meta["height"])] + [
            (s["width"], s["height"]) for s in sheets
        ]
        target_image_tokens = sum(
            estimate_image_tokens(w, h, effective_req.provider_profile) for w, h in all_images
        )
        per_provider_image_tokens = estimate_all_providers(all_images)

        raw_total_tokens = raw_code_tokens + raw_history_tokens
        compacted_total_tokens = control_tokens + index_tokens + verbatim_tokens_used + target_image_tokens
        compression_ratio = round(raw_total_tokens / max(1, compacted_total_tokens), 2)

        manifest: dict[str, Any] = {
            "snapshot_id": snapshot_id,
            "generation": generation,
            "parent_snapshot_id": effective_req.parent_snapshot_id,
            "created_at": created_at,
            "workspace_root": str(workspace_root),
            "provider_profile": effective_req.provider_profile.value,
            "control_plane": control_plane,
            "verbatim_blocks": verbatim_blocks,
            "compact_index": compact_index_text,
            "anchors": [a.to_dict() for a in anchors],
            "history_records": history_records_out,
            "modules": [
                {
                    "rel_path": rel,
                    "file_sha256": graph.modules[rel].file_sha256,
                    "line_count": graph.modules[rel].line_count,
                    "text_tokens": graph.modules[rel].text_tokens,
                    "requested_tier": plans[rel].requested_tier.value,
                    "effective_tier": plans[rel].effective_tier.value,
                    "score": plans[rel].score,
                    "auto_promoted": plans[rel].auto_promoted,
                    "reason": plans[rel].reason,
                }
                for rel in sorted(graph.modules)
            ],
            "edges": [
                {"source": e.source, "target": e.target, "kind": e.kind, "label": e.label}
                for e in graph.edges
            ],
            "master_map": map_meta,
            "sheets": sheets,
            "token_accounting": {
                "raw_code_tokens": raw_code_tokens,
                "raw_history_tokens": raw_history_tokens,
                "raw_total_tokens": raw_total_tokens,
                "control_plane_tokens": control_tokens,
                "compact_index_tokens": index_tokens,
                "verbatim_pinned_tokens": verbatim_tokens_used,
                "image_tokens_target": target_image_tokens,
                "image_tokens_by_provider": per_provider_image_tokens,
                "compacted_total_tokens": compacted_total_tokens,
                "compression_ratio": compression_ratio,
                "tokens_saved": max(0, raw_total_tokens - compacted_total_tokens),
                "savings_percent": round(
                    100.0 * (1.0 - compacted_total_tokens / max(1, raw_total_tokens)), 1
                ),
            },
        }
        self.store.save_snapshot(snapshot_id, manifest)
        return manifest

    def prepare_recompaction_brief(self, parent_snapshot_id: str) -> dict[str, Any]:
        """Prepare a crisp single-LLM-call prompt & live staleness report for Compaction #2+."""
        parent = self.store.load_snapshot(parent_snapshot_id)
        ws = Path(parent["workspace_root"])
        changed: list[str] = []
        unchanged: list[str] = []
        missing: list[str] = []

        for m in parent.get("modules", []):
            p = ws / m["rel_path"]
            if not p.exists():
                missing.append(m["rel_path"])
                continue
            sha = sha256_text(p.read_text(encoding="utf-8", errors="replace"))
            if sha != m["file_sha256"]:
                changed.append(m["rel_path"])
            else:
                unchanged.append(m["rel_path"])

        return {
            "parent_snapshot_id": parent_snapshot_id,
            "next_generation": int(parent.get("generation", 1)) + 1,
            "previous_objective": parent.get("control_plane", {}).get("objective", ""),
            "previous_decisions": parent.get("control_plane", {}).get("decisions", []),
            "changed_files_on_disk": changed,
            "unchanged_files": unchanged,
            "missing_files": missing,
            "single_call_instructions": (
                "Perform a single-call recompaction by calling `glanceslice_compact` with "
                f"`parent_snapshot_id='{parent_snapshot_id}'`. "
                "DO NOT summarize code from memory or from prior PNG images. "
                "Instead: (1) update objective/current_state/decisions/open_blockers/next_actions; "
                "(2) list explicit_citations [{path, start_line, end_line, reason}] for any code spans you need verbatim; "
                "(3) classify active files as VERBATIM/CRISP/GLANCE/DROP; "
                "(4) include any new non-code logs/tool outputs in history_items. "
                "GlanceSlice will re-render fresh Generation-1 images from lossless ground truth."
            ),
        }


def _format_compact_index(anchors: list[AnchorRecord]) -> str:
    lines = ["ID   | KIND | PATH / SYMBOL | LINES | TIER | TOKENS"]
    for a in anchors:
        if a.kind == "file":
            lines.append(f"{a.short_id:<4} | FILE | {a.path} | 1-{a.line_end} | {a.priority} | {a.text_tokens}t")
        elif a.kind == "symbol":
            lines.append(
                f"{a.short_id:<4} | SYM  | {a.path}::{a.qualified_name} | {a.line_start}-{a.line_end} | {a.priority} | {a.text_tokens}t"
            )
        elif a.kind == "history":
            lines.append(f"{a.short_id:<4} | HIST | {a.qualified_name} | 1-{a.line_end} | {a.priority} | {a.text_tokens}t")
    return "\n".join(lines)
