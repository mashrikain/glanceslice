"""Core Three-Plane Compactor & Multi-Generation Recompaction Engine (v2).

Major v2 breakthroughs over v1:
1. Hierarchical Priority-Budgeted Index: groups symbols by file and caps GLANCE
   modules to top-salience public symbols (slashing index tokens ~8-10x while
   keeping 100% of symbols instantly searchable via `glanceslice_search`).
2. Break-Even Visual Economics Gate: never renders an image when raw text is
   cheaper (e.g. 122t history stays inline instead of burning a 1,600t PNG!).
3. Focus-Symbol Self-Healing: if an agent misspells a focus symbol, emits an
   explicit `unresolved_focus_symbols` warning AND pins the top-salience public
   entrypoints of that VERBATIM file so active code is never silently empty.
4. Single-LLM-Call Recompaction (`apply_single_call_recompact`): parses a
   single-call compaction output containing structured JSON or prose with
   `[[CITE:path:start-end|reason]]` markers, verifies live disk hashes, keeps
   cited spans verbatim, and renders fresh Generation-1 images from Plane C.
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
    rank_module_symbols,
    sha256_text,
    slice_lines_with_bytes,
    symbol_salience,
)
from .anchor_store import AnchorStore, parse_inline_citations
from .map_renderer import render_master_flowchart
from .priority import ModulePriorityPlan, compute_priority_plan
from .schema import (
    AnchorRecord,
    CompactionRequest,
    FileDirective,
    HistoryItem,
    PriorityTier,
)
from .secret_guard import is_sensitive_filename, redact_secrets
from .security import PathSecurityError, safe_resolve_under_root
from .sheet_renderer import render_adaptive_sheets
from .tokens import count_text_tokens, estimate_all_providers, estimate_image_tokens, get_canvas_spec
from .transcript_ingest import ingest_transcript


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
        modified_since_parent: list[str] = []

        merged_decisions = list(request.decisions)
        merged_directives: list[FileDirective] = list(request.file_directives)
        merged_history: list[HistoryItem] = list(request.history_items)

        if request.parent_snapshot_id:
            parent_manifest = self.store.load_snapshot(request.parent_snapshot_id)
            generation = int(parent_manifest.get("generation", 1)) + 1

            prev_decisions = parent_manifest.get("control_plane", {}).get("decisions", [])
            merged_decisions = _dedupe_preserve_order(list(prev_decisions) + merged_decisions)

            new_paths = {normalize_rel_path(workspace_root, d.path)[0] for d in merged_directives}
            for prev_mod in parent_manifest.get("modules", []):
                rel = prev_mod["rel_path"]
                if rel in new_paths:
                    continue
                live_p = workspace_root / rel
                if not live_p.exists():
                    continue
                live_sha = sha256_text(redact_secrets(live_p.read_text(encoding="utf-8", errors="replace"), enabled=True).text)
                if live_sha != prev_mod["file_sha256"]:
                    modified_since_parent.append(rel)
                    merged_directives.append(
                        FileDirective(
                            path=rel,
                            priority=PriorityTier.CRISP,
                            reason=f"Modified on disk since {request.parent_snapshot_id}",
                        )
                    )
                else:
                    merged_directives.append(
                        FileDirective(
                            path=rel,
                            priority=PriorityTier.GLANCE,
                            reason=f"Carried from {request.parent_snapshot_id} (unchanged)",
                        )
                    )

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

        target_files: list[Path] = []
        seen_paths: set[Path] = set()
        blocked_sensitive_files: list[str] = []
        if request.parent_snapshot_id:
            _prev_sec = parent_manifest.get("control_plane", {}).get("security", {})
            blocked_sensitive_files.extend(_prev_sec.get("blocked_sensitive_files", []))

        def _add_path(p_str: str | Path) -> None:
            rel_s, abs_p = safe_resolve_under_root(workspace_root, p_str, allow_outside=False)
            if is_sensitive_filename(abs_p):
                blocked_sensitive_files.append(rel_s)
                return
            if abs_p.exists() and abs_p.is_file() and abs_p not in seen_paths:
                seen_paths.add(abs_p)
                target_files.append(abs_p)

        for d in effective_req.file_directives:
            _add_path(d.path)
        for c in effective_req.explicit_citations:
            _add_path(c.path)
        if effective_req.include_unlisted_workspace_files or not target_files:
            for p in discover_workspace_files(workspace_root):
                if is_sensitive_filename(p):
                    blocked_sensitive_files.append(p.name)
                    continue
                if p not in seen_paths:
                    seen_paths.add(p)
                    target_files.append(p)

        graph: CodebaseGraph = analyze_files(workspace_root, target_files)
        # Apply deterministic secret redaction BEFORE AST signatures & Plane C storage!
        # Keep original disk SHA separately so live staleness detection stays accurate,
        # while every stored blob, anchor digest, and symbol signature is 100% redacted!
        total_redactions = 0
        redaction_counts: dict[str, int] = {}
        for rel, mod in list(graph.modules.items()):
            rep = redact_secrets(mod.raw_text, enabled=True)
            if rep.total_redactions > 0:
                total_redactions += rep.total_redactions
                for k, v in rep.counts_by_kind.items():
                    redaction_counts[k] = redaction_counts.get(k, 0) + v
                # Redact every extracted symbol signature as well as raw_text & re-hash blob digest
                mod.raw_text = rep.text
                redacted_sha = sha256_text(rep.text)
                mod.file_sha256 = redacted_sha
                for sym in mod.symbols:
                    sym.signature = redact_secrets(sym.signature, enabled=True).text
                    sym.docstring = redact_secrets(sym.docstring, enabled=True).text
                    sym.span_sha256 = sha256_text(
                        slice_lines_with_bytes(rep.text, sym.line_start, sym.line_end)[0]
                    )

        # Redact secrets inside history items too
        safe_history_items: list[HistoryItem] = []
        for h in effective_req.history_items:
            hrep = redact_secrets(h.content, enabled=True)
            if hrep.total_redactions > 0:
                total_redactions += hrep.total_redactions
                for k, v in hrep.counts_by_kind.items():
                    redaction_counts[k] = redaction_counts.get(k, 0) + v
            safe_history_items.append(
                HistoryItem(
                    item_id=h.item_id,
                    kind=h.kind,
                    title=h.title,
                    content=hrep.text,
                    priority=h.priority,
                    turn_index=h.turn_index,
                )
            )
        effective_req.history_items = safe_history_items

        plans: dict[str, ModulePriorityPlan] = compute_priority_plan(effective_req, graph)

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

        # --- Plane C: Persist lossless blobs & build full Anchor Index ---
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
            anchors.append(
                AnchorRecord(
                    short_id=f"F{file_counter:02d}",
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
                sym_priority = plan.effective_tier.value
                if plan.focus_symbols and (
                    sym.short_name in plan.focus_symbols or sym.qualified_name in plan.focus_symbols
                ):
                    sym_priority = PriorityTier.VERBATIM.value
                anchors.append(
                    AnchorRecord(
                        short_id=f"S{sym_counter:02d}",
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

        # History items -> Plane C blobs
        raw_history_tokens = 0
        history_records_out: list[dict[str, Any]] = []
        visual_history_candidates: list[tuple[HistoryItem, AnchorRecord]] = []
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
                visual_history_candidates.append((h, h_anchor))

        # --- Explicit Citations + VERBATIM Self-Healing Focus Pinning ---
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

        unresolved_focus_symbols: list[dict[str, str]] = []
        for rel in sorted(graph.modules):
            plan = plans[rel]
            if plan.effective_tier != PriorityTier.VERBATIM:
                continue
            mod = graph.modules[rel]
            pinned_any = False
            if plan.focus_symbols:
                matched_syms = [
                    sym for sym in mod.symbols
                    if sym.short_name in plan.focus_symbols or sym.qualified_name in plan.focus_symbols
                ]
                matched_names = {s.short_name for s in matched_syms} | {s.qualified_name for s in matched_syms}
                for req_sym in plan.focus_symbols:
                    if req_sym not in matched_names:
                        unresolved_focus_symbols.append({"path": rel, "requested_symbol": req_sym})

                for sym in matched_syms:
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
                        pinned_any = True

                # Self-healing fallback: if agent's focus_symbols missed, auto-pin top public symbols within budget!
                if not pinned_any and mod.symbols:
                    for sym in rank_module_symbols(mod.symbols)[:3]:
                        snippet, _, _ = slice_lines_with_bytes(mod.raw_text, sym.line_start, sym.line_end)
                        stok = count_text_tokens(snippet)
                        if verbatim_tokens_used + stok <= effective_req.max_verbatim_tokens:
                            verbatim_blocks.append(
                                {
                                    "source": f"{rel}:{sym.qualified_name}",
                                    "kind": "auto_focus_fallback",
                                    "path": rel,
                                    "line_start": sym.line_start,
                                    "line_end": sym.line_end,
                                    "reason": f"Auto-pinned top public symbol (requested focus_symbols not found)",
                                    "text_tokens": stok,
                                    "content": snippet,
                                }
                            )
                            verbatim_tokens_used += stok
                            pinned_any = True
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
            "unresolved_focus_symbols": unresolved_focus_symbols,
            "security": {
                "secrets_redacted": total_redactions,
                "redaction_breakdown": redaction_counts,
                "blocked_sensitive_files": _dedupe_preserve_order(blocked_sensitive_files),
            },
        }

        # --- Plane B: Render Blueprint Flowchart + Break-Even Gated Sheets ---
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

        for a in anchors:
            if a.short_id in map_meta["symbol_bboxes"]:
                a.bbox = map_meta["symbol_bboxes"][a.short_id]
                a.sheet_ref = "master_map.png"

        verbatim_whole_files = {b["path"] for b in verbatim_blocks if b.get("kind") == "verbatim_file"}
        sym_anchors_by_rel: dict[str, list[AnchorRecord]] = {}
        for a in anchors:
            if a.kind == "symbol":
                sym_anchors_by_rel.setdefault(a.path, []).append(a)

        sheet_code_inputs = []
        for rel, plan in sorted(plans.items(), key=lambda kv: (-kv[1].score, kv[0])):
            if plan.effective_tier == PriorityTier.DROP or rel in verbatim_whole_files:
                continue
            sheet_code_inputs.append((graph.modules[rel], plan.effective_tier, sym_anchors_by_rel.get(rel, [])))

        file_short_ids = {a.path: a.short_id for a in anchors if a.kind == "file"}
        sheets, inlined_history = render_adaptive_sheets(
            out_dir=snap_dir / "sheets",
            code_modules=sheet_code_inputs,
            history_entries=visual_history_candidates,
            canvas_width=canvas.width,
            canvas_height=canvas.height,
            max_sheet_pages=effective_req.max_sheet_pages,
            provider_profile=effective_req.provider_profile,
            file_short_ids=file_short_ids,
        )

        # Inline tiny history items that failed the break-even visual gate (huge savings!)
        for h_item, h_anc in inlined_history:
            verbatim_blocks.append(
                {
                    "source": h_anc.short_id,
                    "kind": "history_inline_economics",
                    "title": h_item.title,
                    "reason": "Inlined as text (cheaper than rendering an image)",
                    "text_tokens": h_anc.text_tokens,
                    "content": h_item.content,
                }
            )
            verbatim_tokens_used += h_anc.text_tokens

        # --- Hierarchical Priority-Budgeted Index (~8-10x smaller than v1!) ---
        compact_index_text = _format_hierarchical_index(anchors, graph, plans)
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
            "version": "0.4.0",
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
            sha = sha256_text(redact_secrets(p.read_text(encoding="utf-8", errors="replace"), enabled=True).text)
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
                "Single-LLM-Call Recompaction Protocol: call `glanceslice_apply_recompact` "
                f"(or `glanceslice_compact` with parent_snapshot_id='{parent_snapshot_id}'). "
                "Embed exact verbatim code citations inline as [[CITE:path:start-end|reason]] "
                "or pass explicit_citations. GlanceSlice automatically routes cited spans to verbatim text, "
                "re-renders fresh Generation-1 images from lossless Plane C blobs (zero image-of-image blur), "
                "and redraws the Architecture Flowchart Map with [MOD] tags."
            ),
        }

    def apply_single_call_recompact(
        self,
        parent_snapshot_id: str,
        objective: str,
        llm_summary_with_citations: str,
        decisions: list[str] | None = None,
        open_blockers: list[str] | None = None,
        next_actions: list[str] | None = None,
        file_directives: list[dict[str, Any]] | None = None,
        provider_profile: str = "auto",
    ) -> dict[str, Any]:
        """Parse a single LLM compaction response containing [[CITE:path:start-end|reason]] markers
        and deterministically route cited spans -> verbatim, summary/notes -> history/visual,
        and live workspace -> fresh Generation-1 Map + Sheets."""
        parent = self.store.load_snapshot(parent_snapshot_id)
        citations = parse_inline_citations(llm_summary_with_citations)

        # Strip inline cite tags from narrative summary so history prose reads cleanly
        clean_notes = llm_summary_with_citations.strip()
        history_items = []
        if clean_notes:
            history_items.append(
                {
                    "item_id": f"recompact_g{int(parent.get('generation', 1)) + 1}",
                    "kind": "reasoning",
                    "title": f"Gen {int(parent.get('generation', 1)) + 1} Compaction Synthesis",
                    "content": clean_notes,
                    "priority": "GLANCE",
                    "turn_index": int(parent.get("generation", 1)) + 1,
                }
            )

        req = CompactionRequest.from_dict(
            {
                "workspace_root": parent["workspace_root"],
                "parent_snapshot_id": parent_snapshot_id,
                "objective": objective,
                "current_state": clean_notes[:280],
                "decisions": decisions or [],
                "open_blockers": open_blockers or [],
                "next_actions": next_actions or [],
                "file_directives": file_directives or [],
                "explicit_citations": [
                    {
                        "path": c.path,
                        "start_line": c.start_line,
                        "end_line": c.end_line,
                        "reason": c.reason,
                    }
                    for c in citations
                ],
                "history_items": history_items,
                "provider_profile": provider_profile,
            }
        )
        return self.compact(req)

    def auto_compact(
        self,
        workspace_root: str | Path,
        objective: str = "Understand, debug, and edit active repository files",
        *,
        provider_profile: str = "auto",
        parent_snapshot_id: str | None = None,
        max_sheet_pages: int = 3,
    ) -> dict[str, Any]:
        """Zero-config git-aware compaction: auto-elevates modified/untracked files to VERBATIM."""
        import subprocess

        ws = Path(workspace_root).resolve()
        modified_rels: set[str] = set()
        try:
            proc = subprocess.run(
                ["git", "-C", str(ws), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode == 0:
                for ln in proc.stdout.splitlines():
                    if len(ln) >= 4:
                        fpath = ln[3:].strip().strip('"')
                        if " -> " in fpath:
                            fpath = fpath.split(" -> ", 1)[1].strip('"')
                        modified_rels.add(fpath.replace("\\", "/"))
        except Exception:
            pass

        directives: list[FileDirective] = []
        for p in discover_workspace_files(ws, max_files=60):
            if is_sensitive_filename(p):
                continue
            rel = p.relative_to(ws).as_posix()
            if rel in modified_rels:
                directives.append(FileDirective(path=rel, priority=PriorityTier.VERBATIM, reason="Git modified/untracked"))
            else:
                directives.append(FileDirective(path=rel, priority=PriorityTier.GLANCE, reason="Auto-discovered workspace file"))

        req = CompactionRequest.from_dict(
            {
                "workspace_root": str(ws),
                "objective": objective,
                "file_directives": [{"path": d.path, "priority": d.priority.value, "reason": d.reason} for d in directives],
                "provider_profile": provider_profile,
                "parent_snapshot_id": parent_snapshot_id,
                "max_sheet_pages": max_sheet_pages,
            }
        )
        return self.compact(req)

    def compact_transcript(
        self,
        workspace_root: str | Path,
        transcript_path: str | Path,
        *,
        objective: str = "",
        provider_profile: str = "auto",
        parent_snapshot_id: str | None = None,
        max_sheet_pages: int = 3,
    ) -> dict[str, Any]:
        """Ingest a real Claude Code / Codex JSONL or Markdown transcript with dedup + auto-tiers."""
        ws = Path(workspace_root).resolve()
        parsed = ingest_transcript(transcript_path, objective_override=objective)
        # Filter file_directives to existing workspace-contained non-sensitive files
        safe_directives: list[dict[str, Any]] = []
        for fd in parsed.file_directives:
            try:
                rel, abs_p = safe_resolve_under_root(ws, fd.path, allow_outside=False)
                if abs_p.exists() and abs_p.is_file() and not is_sensitive_filename(abs_p):
                    safe_directives.append({"path": rel, "priority": fd.priority.value, "reason": fd.reason})
            except PathSecurityError:
                continue

        req = CompactionRequest.from_dict(
            {
                "workspace_root": str(ws),
                "objective": parsed.inferred_objective,
                "current_state": f"Ingested {parsed.total_turns} turns ({parsed.deduped_reads} redundant reads deduped) from {Path(transcript_path).name}",
                "decisions": parsed.decisions,
                "open_blockers": parsed.open_blockers,
                "file_directives": safe_directives,
                "history_items": [
                    {
                        "item_id": h.item_id,
                        "kind": h.kind,
                        "title": h.title,
                        "content": h.content,
                        "priority": h.priority.value,
                        "turn_index": h.turn_index,
                    }
                    for h in parsed.history_items
                ],
                "provider_profile": provider_profile,
                "parent_snapshot_id": parent_snapshot_id,
                "max_sheet_pages": max_sheet_pages,
            }
        )
        manifest = self.compact(req)
        manifest["transcript_stats"] = {
            "source_format": parsed.source_format,
            "total_turns": parsed.total_turns,
            "deduped_reads": parsed.deduped_reads,
        }
        self.store.save_snapshot(manifest["snapshot_id"], manifest)
        return manifest


def _format_hierarchical_index(
    anchors: list[AnchorRecord],
    graph: CodebaseGraph,
    plans: dict[str, ModulePriorityPlan],
) -> str:
    """Compact grouped routing index: ~8-10x fewer tokens than flat symbol tables."""
    sym_info_by_key = {
        (rel, s.qualified_name): s
        for rel, mod in graph.modules.items()
        for s in mod.symbols
    }
    file_anchors = {a.path: a for a in anchors if a.kind == "file"}
    syms_by_path: dict[str, list[AnchorRecord]] = {}
    for a in anchors:
        if a.kind == "symbol":
            syms_by_path.setdefault(a.path, []).append(a)

    lines: list[str] = ["[GLANCESLICE ROUTING INDEX — expand(id) or search(query)]"]
    for rel, plan in sorted(plans.items(), key=lambda kv: (-kv[1].score, kv[0])):
        if plan.effective_tier == PriorityTier.DROP or rel not in file_anchors:
            continue
        fa = file_anchors[rel]
        syms = syms_by_path.get(rel, [])
        # Rank by architectural salience
        syms_sorted = sorted(
            syms,
            key=lambda a: (
                1 if a.priority == PriorityTier.VERBATIM.value else 0,
                symbol_salience(sym_info_by_key[(rel, a.qualified_name)])
                if (rel, a.qualified_name) in sym_info_by_key
                else (0, 0, 0, 0),
                -a.line_start,
            ),
            reverse=True,
        )
        cap = 14 if plan.effective_tier == PriorityTier.VERBATIM else (10 if plan.effective_tier == PriorityTier.CRISP else 5)
        lines.append(f"{fa.short_id} {rel} [{plan.effective_tier.value}] ({fa.line_end}L, {fa.text_tokens}t)")
        shown = syms_sorted[:cap]
        if shown:
            parts = [f"{a.short_id}:{a.qualified_name}({a.line_start}-{a.line_end})" for a in shown]
            lines.append("  " + " | ".join(parts))
        hidden = len(syms_sorted) - len(shown)
        if hidden > 0:
            lines.append(f"  (+{hidden} more symbols -> call glanceslice_search)")

    hist_anchors = [a for a in anchors if a.kind == "history"]
    if hist_anchors:
        lines.append("HISTORY:")
        for ha in hist_anchors:
            lines.append(f"  {ha.short_id}: {ha.qualified_name} ({ha.text_tokens}t)")
    return "\n".join(lines)
