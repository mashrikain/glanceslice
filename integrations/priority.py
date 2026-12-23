"""Graph-aware priority propagation and auto-promotion engine.

Combines the calling agent's explicit intuition (file_directives,
explicit_citations, objective, blockers) with static dependency topology
so critical 1-hop dependencies are never silently dropped or blurred.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

from .analyzer import CodebaseGraph, normalize_rel_path
from .schema import CompactionRequest, PriorityTier

TIER_SEED_SCORE: dict[PriorityTier, float] = {
    PriorityTier.VERBATIM: 1.00,
    PriorityTier.CRISP: 0.72,
    PriorityTier.GLANCE: 0.35,
    PriorityTier.DROP: 0.00,
}


@dataclasses.dataclass
class ModulePriorityPlan:
    rel_path: str
    requested_tier: PriorityTier
    effective_tier: PriorityTier
    score: float
    reason: str
    auto_promoted: bool = False
    focus_symbols: list[str] = dataclasses.field(default_factory=list)


def _tokenize_terms(text: str) -> set[str]:
    return {
        tok.lower()
        for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text)
        if tok.lower() not in {"the", "and", "for", "with", "that", "this", "from", "into", "file", "code"}
    }


def compute_priority_plan(
    request: CompactionRequest,
    graph: CodebaseGraph,
) -> dict[str, ModulePriorityPlan]:
    root = Path(request.workspace_root).resolve()

    directives_by_rel: dict[str, tuple[PriorityTier, str, list[str]]] = {}
    for d in request.file_directives:
        rel, _ = normalize_rel_path(root, d.path)
        directives_by_rel[rel] = (d.priority, d.reason, list(d.focus_symbols))

    cited_rels: set[str] = set()
    for c in request.explicit_citations:
        rel, _ = normalize_rel_path(root, c.path)
        cited_rels.add(rel)

    intent_terms = _tokenize_terms(
        " ".join([request.objective, request.current_state] + request.open_blockers + request.next_actions)
    )

    # Seed base scores
    base_scores: dict[str, float] = {}
    requested_tiers: dict[str, PriorityTier] = {}
    reasons: dict[str, str] = {}
    focus_map: dict[str, list[str]] = {}

    for rel, mod in graph.modules.items():
        if rel in directives_by_rel:
            tier, rsn, fsyms = directives_by_rel[rel]
            requested_tiers[rel] = tier
            base_scores[rel] = TIER_SEED_SCORE[tier]
            reasons[rel] = rsn or f"Agent requested {tier.value}"
            focus_map[rel] = fsyms
        elif rel in cited_rels:
            requested_tiers[rel] = PriorityTier.VERBATIM
            base_scores[rel] = 1.0
            reasons[rel] = "Contains explicit verbatim line citation"
            focus_map[rel] = []
        else:
            requested_tiers[rel] = PriorityTier.GLANCE
            base_scores[rel] = 0.28
            reasons[rel] = "Workspace context (unlisted by agent)"
            focus_map[rel] = []

        # If explicitly cited, guarantee floor >= CRISP even if file directive was lower
        if rel in cited_rels and requested_tiers[rel] != PriorityTier.DROP:
            base_scores[rel] = max(base_scores[rel], 0.90)

        # Objective lexical relevance boost
        if requested_tiers[rel] != PriorityTier.DROP and intent_terms:
            mod_terms = _tokenize_terms(rel + " " + " ".join(s.short_name for s in mod.symbols))
            overlap = len(intent_terms & mod_terms)
            if overlap > 0:
                base_scores[rel] = min(1.0, base_scores[rel] + min(0.18, 0.06 * overlap))

    # 2-hop graph propagation (damped Personalized PageRank style)
    scores = dict(base_scores)
    adjacency: dict[str, list[tuple[str, float]]] = {rel: [] for rel in graph.modules}
    for e in graph.edges:
        if e.source in adjacency and e.target in adjacency:
            # Dependency target is slightly stronger than reverse caller
            adjacency[e.source].append((e.target, e.weight))
            adjacency[e.target].append((e.source, e.weight * 0.55))

    for _ in range(2):
        next_scores = dict(base_scores)
        for src, nbrs in adjacency.items():
            if requested_tiers[src] == PriorityTier.DROP:
                continue
            src_score = scores[src]
            if src_score < 0.50 or not nbrs:
                continue
            norm = max(1.0, sum(w for _, w in nbrs))
            for dst, w in nbrs:
                if requested_tiers[dst] == PriorityTier.DROP:
                    continue
                boost = 0.38 * src_score * (w / norm)
                next_scores[dst] = min(0.98, max(next_scores[dst], base_scores[dst] + boost))
        scores = next_scores

    # Detect direct 1-hop dependencies of VERBATIM modules for explicit auto-promotion
    verbatim_rels = {
        rel for rel, t in requested_tiers.items() if t == PriorityTier.VERBATIM
    } | cited_rels
    direct_dep_reasons: dict[str, str] = {}
    for e in graph.edges:
        if e.source in verbatim_rels and e.target in graph.modules:
            if requested_tiers[e.target] == PriorityTier.GLANCE:
                direct_dep_reasons[e.target] = (
                    f"Auto-promoted to CRISP: VERBATIM `{Path(e.source).name}` {e.kind}s `{e.label or Path(e.target).name}`"
                )

    plans: dict[str, ModulePriorityPlan] = {}
    for rel in sorted(graph.modules):
        req_tier = requested_tiers[rel]
        score = round(scores[rel], 4)
        auto_promoted = False
        effective = req_tier
        reason = reasons[rel]

        if req_tier == PriorityTier.DROP and rel not in cited_rels:
            effective = PriorityTier.DROP
            score = 0.0
        elif rel in direct_dep_reasons:
            effective = PriorityTier.CRISP
            score = max(score, 0.75)
            auto_promoted = True
            reason = direct_dep_reasons[rel]
        elif req_tier == PriorityTier.GLANCE and score >= 0.68:
            effective = PriorityTier.CRISP
            auto_promoted = True
            reason = f"Auto-promoted to CRISP by graph/objective score ({score:.2f})"

        plans[rel] = ModulePriorityPlan(
            rel_path=rel,
            requested_tier=req_tier,
            effective_tier=effective,
            score=score,
            reason=reason,
            auto_promoted=auto_promoted,
            focus_symbols=focus_map[rel],
        )

    return plans
