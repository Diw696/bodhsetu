"""The impact router: what a comparison means for the signed-in person.

* ``GET  /api/impact``          one version pair: every change's impact and this person's verdict
* ``POST /api/impact/explain``  the same, explained in plain words (one model call, checked)
* ``GET  /api/impact/briefing`` across the person's policies: updates that may concern them
* ``POST /api/impact/dismiss``  hide (or restore) one update for this person
* ``GET  /api/impact/facts``    the profile facts used, and the ones still missing

An anonymous caller gets the impacts with every verdict computed against an
empty profile (so nothing is claimed about them) and nothing is stored.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.auth import get_ask_profile, get_first_name
from backend.app.api.dependencies import Repository, get_repository
from backend.app.api.errors import ApiError
from backend.app.api.visibility import hidden_document_ids, viewer_contact
from backend.app.impact.assessor import Person
from backend.app.impact.pipeline import run_pipeline
from backend.app.impact.schemas import ChangeImpact, ImpactAssessment
from backend.app.impact.service import ImpactNotFound, ImpactService, missing_summary, relevant, summarise_verdicts

logger = logging.getLogger("niyamsetu.impact.api")

__all__ = ["impact_router", "build_service", "person_for", "item_payload"]

impact_router = APIRouter(prefix="/impact", tags=["impact"])

_ID = r"^VER-[0-9A-Za-z]{1,20}$"


def _provider() -> Optional[Any]:
    from backend.app.watch.service import _model_provider

    return _model_provider()


def build_service(repository: Repository, *, with_model: bool = True) -> ImpactService:
    from backend.app.comparison.api import get_comparison_service

    return ImpactService(getattr(repository, "url", None), get_comparison_service(),
                         provider=_provider() if with_model else None)


def person_for(request: Request, url: Optional[str]) -> Tuple[str, Person]:
    from backend.app.persona.repository import FactStore

    contact = viewer_contact(request)
    confirmed: Dict[str, str] = {}
    if contact:
        try:
            confirmed = FactStore(url).confirmed(contact)
        except Exception as exc:  # noqa: BLE001 - memory is optional
            logger.warning("facts unavailable (%s)", type(exc).__name__)
    return contact, Person(get_ask_profile(request) if contact else {}, confirmed)


def item_payload(impact: ChangeImpact, a: ImpactAssessment) -> Dict[str, Any]:
    return {
        "row_id": impact.row_id, "headline": impact.headline, "category": impact.category, "tier": impact.tier,
        "summary": impact.summary, "change_type": impact.change_type, "direction": impact.direction,
        "type_origin": impact.type_origin, "confidence": impact.confidence,
        "groups": [g.model_dump() for g in impact.affected_groups], "states": impact.states,
        "conditions": [c.model_dump() for c in impact.conditions], "dates": [d.model_dump() for d in impact.dates],
        "evidence": [e.model_dump() for e in impact.evidence],
        "verdict": a.verdict, "reason": a.reason, "matched_facts": a.matched_facts,
        "missing_facts": a.missing_facts, "path": a.path, "dismissed": a.dismissed,
        "evidence_ids": a.evidence_ids, "assessed_at": a.assessed_at,
        "base_version_id": impact.base_version_id, "compare_version_id": impact.compare_version_id,
        "document_id": impact.document_id,
    }


def _run(request: Request, repository: Repository, base: str, compare: str, *, with_model: bool = True,
         explain: bool = False):
    url = getattr(repository, "url", None)
    contact, person = person_for(request, url)
    service = build_service(repository, with_model=with_model)
    hidden = hidden_document_ids(contact, url)
    from backend.app.comparison.service import ComparisonNotFound, InvalidComparison

    try:
        impacts, assessments, meta, explanation, trace = run_pipeline(
            service, contact, person, base, compare, hidden=hidden, explain=explain,
            first_name=get_first_name(request) if contact else None)
    except ImpactNotFound:
        raise ApiError("VERSION_NOT_FOUND", "No such version.", status.HTTP_404_NOT_FOUND) from None
    except (InvalidComparison, ComparisonNotFound) as exc:
        raise ApiError("VALIDATION_ERROR", str(exc), status.HTTP_422_UNPROCESSABLE_CONTENT) from None
    meta = {**meta, "pipeline": trace.model_dump(), "explanation": explanation}
    _audit(contact, url, trace, explanation, base, compare)
    return contact, person, service, impacts, assessments, meta


def _audit(contact: str, url: Optional[str], trace, explanation, base: str, compare: str) -> None:
    from backend.app.supervisor.audit import RunRecord, StepRecord, account_ref, new_request_id, record_event, record_run

    stages = trace.stages
    evidence = next((s.detail for s in stages if s.name == "evidence_check"), {}) or {}
    run = RunRecord(
        request_id=new_request_id(), account_ref=account_ref(contact), operation="impact",
        intents=["impact"] + (["explain"] if explanation is not None else []),
        steps=[StepRecord(name=s.name, agent="Impact pipeline", status=s.status, ms=s.ms, llm_calls=s.model_calls,
                          output_schema={"personal_impact": "ImpactAssessment[]",
                                         "explanation": "Explanation"}.get(s.name, "ChangeImpact[]"))
               for s in stages],
        models=[m for m in [(explanation or {}).get("model")] if m],
        status="failed" if any(s.status == "failed" for s in stages) else "ok",
        verification={"evidence_verified": evidence.get("evidence_verified"),
                      "evidence_unverified": evidence.get("evidence_unverified"),
                      "downgraded": evidence.get("downgraded"),
                      "explanation": (explanation or {}).get("status")},
        duration_ms=trace.total_ms, llm_calls=trace.model_calls, prompt_tokens=trace.prompt_tokens,
        completion_tokens=trace.completion_tokens)
    record_run(run, url)
    record_event("impact_requested", contact, url, request_id=run.request_id, base_version_id=base,
                 compare_version_id=compare)


def _profile_view(person: Person, assessments) -> Dict[str, Any]:
    return {"signed_in": bool(person.profile or person.confirmed),
            "used": [u.model_dump() for u in person.fact_uses()],
            "missing": missing_summary(assessments)}


@impact_router.get("", summary="What each change in a version pair means for you")
def pair_impact(
    request: Request,
    base_version_id: str = Query(..., pattern=_ID),
    compare_version_id: str = Query(..., pattern=_ID),
    repository: Repository = Depends(get_repository),
) -> Dict[str, Any]:
    started = time.perf_counter()
    contact, person, service, impacts, assessments, meta = _run(request, repository, base_version_id,
                                                                compare_version_id, with_model=True)
    items = [item_payload(i, a) for i, a in zip(impacts, assessments)]
    return {
        "base_version_id": base_version_id, "compare_version_id": compare_version_id,
        "document_id": meta.get("document_id"),
        "counts": summarise_verdicts([a for i, a in zip(impacts, assessments) if i.tier != "minor"]),
        "counts_note": "Counts of changes by how they relate to your profile -- not a measure of how much "
                       "the policy affects you.",
        "items": items, "profile": _profile_view(person, assessments),
        "meta": {**{k: v for k, v in meta.items() if k in ("cached", "reused_assessments", "new_assessments", "rejected")},
                 "timings_ms": {**service.timings, "total": round((time.perf_counter() - started) * 1000, 1)},
                 "usage": service.usage, "stored": bool(contact) and service.store.ready,
                 "pipeline": meta.get("pipeline")},
    }


class PairIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version_id: str = Field(..., pattern=_ID)
    compare_version_id: str = Field(..., pattern=_ID)


@impact_router.post("/explain", summary="The verified verdicts, explained in plain words")
def explain(body: PairIn, request: Request, repository: Repository = Depends(get_repository)) -> Dict[str, Any]:
    contact, person, service, impacts, assessments, meta = _run(request, repository, body.base_version_id,
                                                                body.compare_version_id, explain=True)
    return {"explanation": meta.get("explanation") or {"text": "", "status": "failed", "markers": {}},
            "counts": summarise_verdicts(assessments), "pipeline": meta.get("pipeline")}


class DismissIn(PairIn):
    row_id: str = Field(..., min_length=1, max_length=120)
    dismissed: bool = True


@impact_router.post("/dismiss", summary="Hide or restore one update for you")
def dismiss(body: DismissIn, request: Request, repository: Repository = Depends(get_repository)) -> Dict[str, Any]:
    url = getattr(repository, "url", None)
    contact = viewer_contact(request)
    if not contact:
        raise ApiError("AUTH_REQUIRED", "Sign in to manage your updates.", status.HTTP_401_UNAUTHORIZED)
    service = build_service(repository, with_model=False)
    try:
        service.check_visible(body.base_version_id, body.compare_version_id, hidden_document_ids(contact, url))
    except ImpactNotFound:
        raise ApiError("VERSION_NOT_FOUND", "No such version.", status.HTTP_404_NOT_FOUND) from None
    done = service.store.dismiss(contact, body.base_version_id, body.compare_version_id, body.row_id, body.dismissed)
    return {"dismissed": body.dismissed, "updated": done}


@impact_router.get("/briefing", summary="Policy updates that may concern you, across your policies")
def briefing(request: Request, repository: Repository = Depends(get_repository)) -> Dict[str, Any]:
    url = getattr(repository, "url", None)
    contact, person = person_for(request, url)
    service = build_service(repository, with_model=False)
    hidden = hidden_document_ids(contact, url)
    updates: List[Dict[str, Any]] = []
    all_assessments: List[ImpactAssessment] = []
    policies = []
    for pair in service.latest_pairs(hidden):
        try:
            impacts, assessments, _ = service.assess_pair(contact, person, pair["base_version_id"],
                                                          pair["compare_version_id"], hidden=hidden)
        except Exception as exc:  # noqa: BLE001 - one policy failing does not hide the rest
            logger.warning("briefing: %s skipped (%s)", pair["document_id"], type(exc).__name__)
            continue
        all_assessments.extend(a for i, a in zip(impacts, assessments) if i.tier != "minor")
        counts = summarise_verdicts([a for i, a in zip(impacts, assessments) if i.tier != "minor"])
        policies.append({"document_id": pair["document_id"], "title": pair.get("title"),
                         "base_version_id": pair["base_version_id"], "compare_version_id": pair["compare_version_id"],
                         "base_label": pair.get("base_label"), "compare_label": pair.get("compare_label"),
                         "compare_date": pair.get("compare_publication_date"), "counts": counts})
        for impact, a in zip(impacts, assessments):
            if a in relevant([a]) and impact.tier in ("important", "needs_review"):
                updates.append({**item_payload(impact, a), "title": pair.get("title"),
                                "compare_label": pair.get("compare_label"),
                                "compare_date": pair.get("compare_publication_date")})
    order = {"DIRECT_IMPACT": 0, "POSSIBLE_IMPACT": 1}
    updates.sort(key=lambda u: (order.get(u["verdict"], 2), u["tier"] != "important"))
    return {"updates": updates[:12], "policies": policies,
            "counts": summarise_verdicts([a for a in all_assessments if not a.dismissed]),
            "profile": _profile_view(person, all_assessments)}


@impact_router.get("/facts", summary="The profile facts used for impact, and what is missing")
def facts(request: Request, repository: Repository = Depends(get_repository)) -> Dict[str, Any]:
    url = getattr(repository, "url", None)
    contact, person = person_for(request, url)
    if not contact:
        raise ApiError("AUTH_REQUIRED", "Sign in to see your profile facts.", status.HTTP_401_UNAUTHORIZED)
    service = build_service(repository, with_model=False)
    hidden = hidden_document_ids(contact, url)
    everything: List[ImpactAssessment] = []
    for pair in service.latest_pairs(hidden):
        try:
            everything.extend(service.assess_pair(contact, person, pair["base_version_id"],
                                                  pair["compare_version_id"], hidden=hidden)[1])
        except Exception:  # noqa: BLE001
            continue
    return _profile_view(person, everything)
