"""The policy-intelligence orchestrator: one coordinated run, one recorded trace.

    comparison           the existing Compare engine (source of truth for changes)
    change_intelligence  rules extract type, direction, conditions, dates, money;
                         the model may only label substantive rows rules left untyped
    affected_groups      who the text names, and in what role (covered / intermediary / mentioned)
    personal_impact      deterministic verdict per change -- no model
    evidence_check       every verdict that claims relevance must rest on verified evidence
    explanation          one model call over the verified verdicts, checked; rules fallback

The first three stages run inside ``ImpactService.pair_impacts`` (one pass over
the change table, cached per extractor version), so they share one timing and
are reported as such -- the trace never invents a split it did not measure.
Stages run strictly in order: each needs the one before it, so nothing here is
parallel, and the explanation always waits for the verdicts and the check.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field

from backend.app.impact.assessor import Person
from backend.app.impact.explainer import explain_impacts
from backend.app.impact.schemas import ChangeImpact, ImpactAssessment
from backend.app.impact.service import ImpactService, missing_summary

__all__ = ["PipelineStage", "PipelineTrace", "run_pipeline", "evidence_gate"]

StageName = Literal["comparison+change_intelligence+affected_groups", "personal_impact",
                    "evidence_check", "explanation"]


class PipelineStage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StageName
    status: Literal["ok", "cached", "skipped", "failed"]
    ms: float
    model_calls: int = 0
    detail: Dict[str, Any] = Field(default_factory=dict)


class PipelineTrace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stages: List[PipelineStage] = Field(default_factory=list)
    total_ms: float = 0.0
    model_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0


def evidence_gate(pairs: Sequence[Tuple[ChangeImpact, ImpactAssessment]]) -> Tuple[List[ImpactAssessment], Dict[str, int]]:
    """No relevance claim without verified evidence.

    A DIRECT or POSSIBLE verdict whose evidence ids are not all verified quotes
    of this change is downgraded to INSUFFICIENT_EVIDENCE, with the reason said.
    """
    out: List[ImpactAssessment] = []
    stats = {"changes": 0, "evidence_verified": 0, "evidence_unverified": 0, "downgraded": 0}
    for impact, a in pairs:
        stats["changes"] += 1
        verified_ids = {e.id for e in impact.evidence if e.verified}
        stats["evidence_verified"] += len(verified_ids)
        stats["evidence_unverified"] += sum(1 for e in impact.evidence if not e.verified)
        claims = a.verdict in ("DIRECT_IMPACT", "POSSIBLE_IMPACT")
        if claims and (not a.evidence_ids or not set(a.evidence_ids) <= verified_ids):
            note = "The source passage for this change could not be verified, so no conclusion is drawn."
            a = a.model_copy(update={"verdict": "INSUFFICIENT_EVIDENCE", "reason": note, "model_reason": note,
                                     "evidence_ids": [i for i in a.evidence_ids if i in verified_ids]})
            stats["downgraded"] += 1
        out.append(a)
    return out, stats


def _ms(since: float) -> float:
    return round((time.perf_counter() - since) * 1000, 1)


def run_pipeline(service: ImpactService, contact: str, person: Person, base: str, compare: str, *,
                 hidden=frozenset(), explain: bool = False, first_name: Optional[str] = None
                 ) -> Tuple[List[ChangeImpact], List[ImpactAssessment], Dict[str, Any], Optional[Dict[str, Any]], PipelineTrace]:
    """Run every stage in order and record what actually ran."""
    started = time.perf_counter()
    trace = PipelineTrace()

    # Stages 1-3, 4 and the evidence check happen inside assess_pair; its timings separate them.
    for k in ("llm_calls", "prompt_tokens", "completion_tokens"):
        service.usage.setdefault(k, 0)
    calls_before = service.usage["llm_calls"]
    impacts, assessments, meta = service.assess_pair(contact, person, base, compare, hidden=hidden)
    groups = sum(len(i.affected_groups) for i in impacts)
    trace.stages.append(PipelineStage(
        name="comparison+change_intelligence+affected_groups",
        status="cached" if meta.get("cached") else "ok", ms=service.timings.get("extract_ms", 0.0),
        model_calls=service.usage["llm_calls"] - calls_before,
        detail={"changes": len(impacts), "groups_found": groups,
                "rejected_by_comparison": meta.get("rejected", 0)}))
    trace.stages.append(PipelineStage(
        name="personal_impact", status="ok", ms=service.timings.get("assess_ms", 0.0),
        detail={"reused": meta.get("reused_assessments", 0), "new": meta.get("new_assessments", 0),
                "decided_by": "rules"}))

    # The gate itself runs inside assess_pair, so Ask and the briefing get it too.
    trace.stages.append(PipelineStage(name="evidence_check", status="ok", ms=service.timings.get("evidence_ms", 0.0),
                                      detail=meta.get("evidence_check") or {}))

    explanation = None
    if explain:
        t = time.perf_counter()
        try:
            explanation = explain_impacts(list(zip(impacts, assessments)), service.provider,
                                          first_name=first_name, profile=person.profile,
                                          missing=missing_summary(assessments))
            usage = explanation.get("usage") or {}
            for k in ("llm_calls", "prompt_tokens", "completion_tokens"):
                service.usage[k] += int(usage.get(k, 0) or 0)
            trace.stages.append(PipelineStage(name="explanation", status="ok", ms=_ms(t),
                                              model_calls=int(usage.get("llm_calls", 0) or 0),
                                              detail={"mode": explanation.get("status"),
                                                      "rejected_drafts": len(explanation.get("rejected") or [])}))
        except Exception as exc:  # noqa: BLE001 - the verdicts stand without the prose
            trace.stages.append(PipelineStage(name="explanation", status="failed", ms=_ms(t),
                                              detail={"error": type(exc).__name__}))
    else:
        trace.stages.append(PipelineStage(name="explanation", status="skipped", ms=0.0))

    trace.total_ms = _ms(started)
    trace.model_calls = service.usage["llm_calls"]
    trace.prompt_tokens = service.usage["prompt_tokens"]
    trace.completion_tokens = service.usage["completion_tokens"]
    return impacts, assessments, meta, explanation, trace
