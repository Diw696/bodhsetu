"""The policy-impact tools, registered in the same registry as every other tool.

Each wraps ``backend.app.impact`` -- nothing here re-implements extraction,
matching or assessment. Inputs are ids and short strings, validated by
Pydantic; access is checked by the impact service (another account's version
is reported as not found). Only ``explain_policy_impact`` may call a model,
and only when the request carries one; its output is checked before return.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from backend.app.agents.tools import ToolContext, ToolError, _pick_pair

__all__ = ["IMPACT_TOOL_SPECS"]

_VER = r"^VER-[0-9A-Za-z]{1,20}$"
_DOC = r"^DOC-[0-9A-Za-z]{1,20}$"


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PairRef(_In):
    document_id: Optional[str] = Field(None, pattern=_DOC)
    base_version_id: Optional[str] = Field(None, pattern=_VER)
    compare_version_id: Optional[str] = Field(None, pattern=_VER)
    years: List[str] = Field(default_factory=list, max_length=4)


class AssessIn(PairRef):
    #: A hypothetical reader ("farmers in Rajasthan") instead of the signed-in one.
    as_group: Optional[str] = Field(None, max_length=40)
    as_state: Optional[str] = Field(None, max_length=40)
    max_items: int = Field(8, ge=1, le=40)


class EvidenceIn(_In):
    base_version_id: str = Field(..., pattern=_VER)
    compare_version_id: str = Field(..., pattern=_VER)
    row_id: str = Field(..., min_length=1, max_length=120)


class GroupsIn(_In):
    text: str = Field(..., min_length=2, max_length=2000)


class RefreshIn(_In):
    pass


class Out(BaseModel):
    model_config = ConfigDict(extra="allow")


def _service(ctx: ToolContext):
    from backend.app.impact.service import ImpactService

    return ImpactService(ctx.url, ctx.comparison_service, provider=getattr(ctx, "impact_provider", None))


def _person(ctx: ToolContext, args: Optional[AssessIn] = None):
    from backend.app.impact.assessor import Person

    if args is not None and (args.as_group or args.as_state):
        # A hypothetical reader: only what the question states, no saved facts.
        profile = {k: v for k, v in (("primary_occupation", args.as_group), ("state", args.as_state)) if v}
        return Person(profile, {})
    confirmed: Dict[str, str] = {}
    if ctx.contact and ctx.fact_store is not None:
        try:
            confirmed = dict(ctx.fact_store.confirmed(ctx.contact))
        except Exception:  # noqa: BLE001
            confirmed = {}
    return Person(ctx.profile, confirmed)


def _pairs(ctx: ToolContext, args: PairRef) -> List[Dict[str, Any]]:
    """The version pair(s) a request is about: explicit, a document's latest, or every policy's latest."""
    if args.base_version_id and args.compare_version_id:
        return [{"base_version_id": args.base_version_id, "compare_version_id": args.compare_version_id,
                 "document_id": args.document_id}]
    service = _service(ctx)
    if args.document_id:
        ctx.require_visible([args.document_id])
        options = ctx.comparison_service.options(include_single_version=True)
        doc = next((d for d in options.get("documents", []) if d.get("document_id") == args.document_id), None)
        if doc is None or not doc.get("pairs"):
            raise ToolError("SINGLE_VERSION", "Only one version of this policy is stored, so nothing has changed yet.")
        pair = _pick_pair(doc["pairs"], args.years)
        return [{"base_version_id": pair["base_version_id"], "compare_version_id": pair["compare_version_id"],
                 "document_id": args.document_id, "title": doc.get("title")}]
    return service.latest_pairs(ctx.hidden)


def _not_found(fn):
    def wrapped(ctx, args):
        from backend.app.impact.service import ImpactNotFound

        try:
            return fn(ctx, args)
        except ImpactNotFound:
            raise ToolError("DOCUMENT_NOT_FOUND", "No such version.") from None
    return wrapped


@_not_found
def extract_change_impacts(ctx: ToolContext, args: PairRef) -> Out:
    service = _service(ctx)
    out = []
    for pair in _pairs(ctx, args):
        impacts, meta = service.pair_impacts(pair["base_version_id"], pair["compare_version_id"], hidden=ctx.hidden)
        out.append({**pair, "cached": meta.get("cached"), "impacts": [i.model_dump() for i in impacts]})
    return Out(pairs=out, usage=service.usage)


def identify_affected_groups(ctx: ToolContext, args: GroupsIn) -> Out:
    from backend.app.impact.lexicon import find_groups, is_subject, label_of

    groups = [{"group": key, "label": label_of(key), "term": term,
               "role": "intermediary" if inter else ("direct" if is_subject(args.text) else "mentioned")}
              for key, term, inter in find_groups(args.text)]
    return Out(groups=groups)


@_not_found
def assess_user_policy_impact(ctx: ToolContext, args: AssessIn) -> Out:
    from backend.app.impact.api import item_payload
    from backend.app.impact.service import missing_summary, summarise_verdicts

    service = _service(ctx)
    person = _person(ctx, args)
    hypothetical = bool(args.as_group or args.as_state)
    results = []
    every = []
    for pair in _pairs(ctx, args):
        impacts, assessments, meta = service.assess_pair(
            "" if hypothetical else ctx.contact, person, pair["base_version_id"], pair["compare_version_id"],
            hidden=ctx.hidden)
        pairs = [(i, a) for i, a in zip(impacts, assessments) if i.tier != "minor"]
        every.extend(a for _, a in pairs)
        order = {"DIRECT_IMPACT": 0, "POSSIBLE_IMPACT": 1, "INSUFFICIENT_EVIDENCE": 2, "NO_DEMONSTRATED_IMPACT": 3}
        tier = {"important": 0, "needs_review": 1, "administrative": 2}
        pairs.sort(key=lambda p: (order[p[1].verdict], tier.get(p[0].tier, 3)))
        results.append({**pair, "counts": summarise_verdicts([a for _, a in pairs]),
                        "items": [item_payload(i, a) for i, a in pairs[: args.max_items]],
                        "_pairs": pairs})
    ctx.impact_cache = [p for r in results for p in r.pop("_pairs")]  # reused by explain, not re-assessed
    return Out(results=results, counts=summarise_verdicts(every), missing=missing_summary(every),
               hypothetical=hypothetical, profile_used=[u.model_dump() for u in person.fact_uses()]
               if not hypothetical else [{"key": "primary_occupation", "display": args.as_group or ""},
                                         {"key": "state", "display": args.as_state or ""}],
               usage=service.usage)


@_not_found
def explain_policy_impact(ctx: ToolContext, args: AssessIn) -> Out:
    """The only impact tool that may call a model; its draft is checked (impact/explainer.py)."""
    from backend.app.impact.explainer import explain_impacts
    from backend.app.impact.service import missing_summary

    pairs = getattr(ctx, "impact_cache", None)
    if not pairs:
        assess_user_policy_impact(ctx, args)
        pairs = getattr(ctx, "impact_cache", [])
    person = _person(ctx, args)
    result = explain_impacts(pairs, getattr(ctx, "impact_provider", None), profile=person.profile,
                             missing=missing_summary([a for _, a in pairs]))
    return Out(**result)


@_not_found
def retrieve_impact_evidence(ctx: ToolContext, args: EvidenceIn) -> Out:
    service = _service(ctx)
    impacts, _ = service.pair_impacts(args.base_version_id, args.compare_version_id, hidden=ctx.hidden)
    impact = next((i for i in impacts if i.row_id == args.row_id), None)
    if impact is None:
        raise ToolError("NOT_FOUND", "No such change in this comparison.")
    return Out(row_id=impact.row_id, headline=impact.headline, evidence=[e.model_dump() for e in impact.evidence])


def refresh_user_impact_assessments(ctx: ToolContext, args: RefreshIn) -> Out:
    if not ctx.contact:
        raise ToolError("AUTH_REQUIRED", "Sign in first.")
    from backend.app.impact.repository import ImpactStore

    return Out(invalidated=ImpactStore(ctx.url).invalidate_user(ctx.contact))


IMPACT_TOOL_SPECS = (
    ("extract_change_impacts", "Structured impact of every verified change in a version pair.", PairRef, extract_change_impacts),
    ("identify_affected_groups", "Who a piece of policy text is about, by audience group.", GroupsIn, identify_affected_groups),
    ("assess_user_policy_impact", "Deterministic verdict per change for the reader's profile.", AssessIn, assess_user_policy_impact),
    ("explain_policy_impact", "Plain-language explanation of the verdicts (checked model call).", AssessIn, explain_policy_impact),
    ("retrieve_impact_evidence", "The quoted clauses and pages behind one change's impact.", EvidenceIn, retrieve_impact_evidence),
    ("refresh_user_impact_assessments", "Drop the reader's stored verdicts so they are recomputed.", RefreshIn, refresh_user_impact_assessments),
)
