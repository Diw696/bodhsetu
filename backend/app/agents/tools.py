"""The tool registry: the only operations an agent may perform.

Each tool is a typed function: a Pydantic input model, a Pydantic output model,
and a body that **reuses** existing business logic (hybrid retrieval, the
curated eligibility rules, the clause aligner and change table, Policy Watch's
store, the citation verifier's normalisation). No tool calls a language model,
so every tool is testable without one, and none accepts SQL, a file path or
code: arguments are ids and short strings, validated before the body runs.

Access control lives here, not in the agents: every tool that takes a document
id checks it against the caller's visibility first, and a document belonging to
another account is reported exactly like a missing one.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Type

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text

from backend.app.agents.conditions import SENTENCE_BREAK, evaluate_conditions, extract_conditions
from backend.app.agents.schemas import (
    CitationCheck,
    ComparisonResult,
    Condition,
    DocumentRef,
    EligibilityResult,
    EvidencePassage,
    GuidanceItem,
    GuidanceResult,
    ProfileResult,
    UpdatesResult,
    VerificationResult,
)
from backend.app.persona.rules import SCHEMES, Known, evaluate, known_values

logger = logging.getLogger("niyamsetu.agents.tools")

__all__ = ["ToolContext", "ToolError", "ToolOutcome", "TOOLS", "call_tool", "tool_catalog"]

_ID = r"^(?:DOC|VER|CLS)-\d{1,10}$"
_STOP = set(
    "the a an of for and or to in on is are am i my me we our this that it its scheme policy "
    "document documents circular guidelines guideline what how which who when where can do does "
    "need required about with from by be will should latest version new old me".split()
)


class ToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class ToolContext:
    """Who is calling and the services the tools may use. Built per request."""

    contact: str
    profile: Dict[str, str]
    url: Optional[str]
    ask_service: Any
    comparison_service: Any = None
    fact_store: Any = None
    watch_store: Any = None
    #: The configured model, for the one checked impact explanation. None = rules only.
    impact_provider: Any = None
    #: (impact, assessment) pairs from the last assessment in this request, reused by explain.
    impact_cache: Optional[List[Any]] = None
    _hidden: Optional[Set[str]] = field(default=None, repr=False)
    #: Counted for the metrics line; never contents.
    calls: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def hidden(self) -> Set[str]:
        if self._hidden is None:
            from backend.app.api.visibility import hidden_document_ids

            self._hidden = hidden_document_ids(self.contact, self.url)
        return self._hidden

    def require_visible(self, document_ids: List[str]) -> None:
        for doc in document_ids:
            if doc in self.hidden:
                raise ToolError("DOCUMENT_NOT_FOUND", f"No document with id {doc}.")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #


class SearchDocumentsIn(_In):
    query: str = Field("", max_length=500)
    limit: int = Field(8, ge=1, le=50)


class SearchSchemesIn(_In):
    query: str = Field("", max_length=500)
    occupation: Optional[str] = Field(None, max_length=40)


class RetrieveEvidenceIn(_In):
    query: str = Field(..., min_length=2, max_length=1000)
    document_ids: List[str] = Field(default_factory=list, max_length=5)
    top_k: int = Field(6, ge=1, le=12)
    history: List[str] = Field(default_factory=list, max_length=6)


class CompareVersionsIn(_In):
    document_id: Optional[str] = Field(None, pattern=_ID)
    base_version_id: Optional[str] = Field(None, pattern=_ID)
    compare_version_id: Optional[str] = Field(None, pattern=_ID)
    years: List[str] = Field(default_factory=list, max_length=4)
    max_rows: int = Field(12, ge=1, le=60)


class EvaluateEligibilityIn(_In):
    scheme_id: Optional[str] = Field(None, max_length=80)
    document_id: Optional[str] = Field(None, pattern=_ID)
    document_title: Optional[str] = Field(None, max_length=300)
    #: Facts stated in the current message, not yet saved. key -> value.
    stated_facts: Dict[str, str] = Field(default_factory=dict)
    evidence: List[EvidencePassage] = Field(default_factory=list, max_length=40)


class GuidanceIn(_In):
    document_id: Optional[str] = Field(None, pattern=_ID)
    evidence: List[EvidencePassage] = Field(default_factory=list, max_length=40)


class UpdatesIn(_In):
    document_id: Optional[str] = Field(None, pattern=_ID)
    limit: int = Field(10, ge=1, le=50)


class ProfileIn(_In):
    pass


class VerifyCitationsIn(_In):
    answer: str = Field("", max_length=20000)
    citations: List[Dict[str, Any]] = Field(default_factory=list, max_length=40)
    evidence: List[EvidencePassage] = Field(default_factory=list, max_length=60)
    #: The full passages the model was given, for the figure check.
    context_texts: List[str] = Field(default_factory=list, max_length=40)


class _List(BaseModel):
    items: List[Any] = Field(default_factory=list)


class DocumentsOut(BaseModel):
    documents: List[DocumentRef]


class SchemesOut(BaseModel):
    schemes: List[Dict[str, Any]]


class EvidenceOut(BaseModel):
    passages: List[EvidencePassage]


# --------------------------------------------------------------------------- #
# Bodies
# --------------------------------------------------------------------------- #


def _words(value: str) -> Set[str]:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9-]+", (value or "").lower()) if w not in _STOP and len(w) > 2}


def search_documents(ctx: ToolContext, args: SearchDocumentsIn) -> DocumentsOut:
    """The caller's visible documents, ranked by how well the title matches."""
    from backend.app.api.visibility import ownership_sql, ownership_tracked
    from backend.app.db.engine import connection

    with connection(ctx.url) as conn:
        where, params = ("TRUE", {})
        if ownership_tracked(conn):
            where, params = ownership_sql(ctx.contact, alias="d")
        rows = conn.execute(
            text(
                "SELECT d.public_id, d.title, COUNT(v.id) AS n, "
                " (ARRAY_AGG(v.public_id ORDER BY v.publication_date DESC NULLS LAST, v.id DESC))[1] AS latest, "
                " (ARRAY_AGG(v.version_label ORDER BY v.publication_date DESC NULLS LAST, v.id DESC))[1] AS label, "
                " MAX(v.publication_date)::text AS published "
                "FROM documents d JOIN document_versions v ON v.document_id = d.id "
                f"WHERE v.extraction_status IN ('ok', 'partial') AND {where} "
                "GROUP BY d.id ORDER BY d.id DESC"
            ),
            params,
        ).mappings().all()
    wanted = _words(args.query)
    docs = []
    for row in rows:
        title_words = _words(row["title"])
        shared = len(wanted & title_words)
        # Two distinctive shared words name a document even when its title is long.
        score = (max(shared / max(len(title_words), 1), 0.5 if shared >= 2 else 0.0)) if wanted else 0.0
        docs.append(DocumentRef(
            document_id=row["public_id"], title=row["title"], version_count=int(row["n"]),
            latest_version_id=row["latest"], latest_label=row["label"],
            publication_date=row["published"], score=round(score, 3),
        ))
    if wanted:
        docs.sort(key=lambda d: -d.score)
    return DocumentsOut(documents=docs[: args.limit])


def search_schemes(ctx: ToolContext, args: SearchSchemesIn) -> SchemesOut:
    """Official schemes the app knows about, and which have checked rules."""
    from rag_module.external.registry import OFFICIAL_SOURCES

    wanted = _words(args.query)
    curated = {s.id for s in SCHEMES}
    out = []
    for src in OFFICIAL_SOURCES:
        audiences = list(src.get("audiences") or [])
        text_words = _words(" ".join(str(src.get(k) or "") for k in ("title", "id", "publisher")))
        score = len(wanted & text_words)
        if args.occupation and args.occupation in audiences:
            score += 1
        if wanted and not score:
            continue
        out.append({"id": src["id"], "title": src["title"], "url": src["url"], "as_of": src.get("as_of"),
                    "audiences": audiences, "has_rules": src["id"] in curated, "score": score})
    out.sort(key=lambda s: -s["score"])
    return SchemesOut(schemes=out[:10])


def _to_evidence(passage: Any) -> List[EvidencePassage]:
    """One retrieved passage as clause-level evidence (a chunk becomes its members)."""
    seg = passage.segment
    meta = seg.metadata or {}
    base = dict(document_id=seg.document_id, version_id=seg.version_id,
                document_title=meta.get("document_title"), score=float(passage.score or 0.0),
                rank=int(passage.rank or 0), source_url=meta.get("source_url"),
                source_kind=str(meta.get("source_kind") or "stored"))
    members = meta.get("members")
    if members:
        return [EvidencePassage(clause_id=m["clause_id"], clause_number=m.get("clause_number"),
                                heading=m.get("heading"), page_start=int(m["page_start"]),
                                page_end=int(m["page_end"]), text=str(m["text"]), **base)
                for m in members if str(m.get("text") or "").strip()]
    return [EvidencePassage(clause_id=seg.clause_id, clause_number=seg.clause_number, heading=seg.heading,
                            page_start=int(seg.page_start), page_end=int(seg.page_end), text=seg.text or "", **base)]


def retrieve_policy_evidence(ctx: ToolContext, args: RetrieveEvidenceIn) -> EvidenceOut:
    """Hybrid (BM25 + dense, RRF, reranked) evidence from the caller's documents only."""
    from rag_module.core.models import RAGQuery

    ctx.require_visible(args.document_ids)
    scopes: List[Optional[str]] = list(args.document_ids) or [None]
    passages: List[EvidencePassage] = []
    seen: Set[str] = set()
    for scope in scopes:
        query = RAGQuery(
            question=args.query, document_ids=[scope] if scope else None, top_k=args.top_k,
            hidden_document_ids=sorted(ctx.hidden), history=list(args.history), use_external=False,
        )
        for raw in ctx.ask_service.retrieve(query):
            for ev in _to_evidence(raw):
                if ev.document_id in ctx.hidden or ev.clause_id in seen:
                    continue
                seen.add(ev.clause_id)
                passages.append(ev)
    return EvidenceOut(passages=passages)


def _known(ctx: ToolContext, stated: Dict[str, str]) -> Dict[str, Known]:
    confirmed: Dict[str, str] = {}
    if ctx.contact and ctx.fact_store is not None:
        try:
            confirmed = dict(ctx.fact_store.confirmed(ctx.contact))
        except Exception as exc:  # noqa: BLE001 - memory is optional
            logger.warning("facts unavailable (%s)", type(exc).__name__)
    known = known_values(confirmed, ctx.profile)
    for key, value in stated.items():
        known[key] = Known(str(value), origin="this message (not saved yet)")
    return known


#: Names that identify a curated scheme unambiguously. The persona keywords
#: include generic words ("internship", "scholarship") that would apply PM
#: Internship's rules to an uploaded AICTE internship policy.
_DISTINCTIVE = {
    "pm-usp-csss-guidelines": ("pm-usp", "pm usp", "pmusp", "central sector scheme of scholarship"),
    "pib-pm-internship": ("prime minister's internship", "prime minister’s internship", "pm internship", "pmis"),
    "pm-kisan-guidelines": ("pm-kisan", "pm kisan", "pmkisan", "kisan samman"),
}


def curated_scheme_named(value: str):
    """The curated scheme this text names unambiguously, or None."""
    lowered = (value or "").lower()
    for scheme in SCHEMES:
        if any(name in lowered for name in _DISTINCTIVE.get(scheme.id, ())):
            return scheme
    return None


def _curated_for(args: EvaluateEligibilityIn):
    if args.scheme_id:
        match = next((s for s in SCHEMES if s.id == args.scheme_id), None)
        if match:
            return match
    return curated_scheme_named(args.document_title or "")


def evaluate_eligibility(ctx: ToolContext, args: EvaluateEligibilityIn) -> EligibilityResult:
    """Deterministic verdicts only. The curated rules when the scheme has them,
    otherwise conditions parsed from the document's own eligibility text."""
    if args.document_id:
        ctx.require_visible([args.document_id])
    known = _known(ctx, args.stated_facts)
    scheme = _curated_for(args)
    if scheme is not None:
        result = evaluate(scheme, known)
        status = {"met": "SATISFIED", "not_met": "NOT_SATISFIED", "unknown": "UNKNOWN"}
        conditions = [
            Condition(id=c["rule_id"], label=c["label"], status=status[c["outcome"]], fact_key=c["fact_key"],
                      your_value=c["your_value"], value_from=c["value_from"], ask=c["ask"], quote=c["quote"],
                      page=c["page"], caveat=c["caveat"], document_id=args.document_id)
            for c in result["checks"]
        ] + [
            Condition(id=f"unchecked_{i}", label=item, status="NEEDS_VERIFICATION")
            for i, item in enumerate(result["unchecked"], start=1)
        ]
        return EligibilityResult(
            scheme=scheme.short, title=scheme.title, document_id=args.document_id, source="curated_rules",
            overall=result["status"], summary=result["summary"], conditions=conditions,
            questions=result["questions"], as_of=scheme.as_of, url=scheme.url,
        )
    pairs = extract_conditions(args.evidence)
    return evaluate_conditions(
        pairs, known, scheme=(args.document_title or args.document_id or "this scheme")[:80],
        title=args.document_title or "", document_id=args.document_id,
    )


_DOC_ITEM = re.compile(
    r"\b(?:certificate|aadhaar|aadhar|bank (?:account|passbook)|passport[- ]size|photograph|mark ?sheet|"
    r"proof of|identity card|id proof|income certificate|domicile|caste certificate|self[- ]declaration|"
    r"affidavit|ration card|land records?|pan card)\b",
    re.IGNORECASE,
)
#: A document is "required" only when the sentence says so: "RBI never asks
#: for bank account details" names a document but requires nothing.
_REQUIRED = re.compile(
    r"\b(?:submit\w*|attach\w*|enclos\w*|upload\w*|produce|furnish\w*|required|requires?|must|should|"
    r"need(?:s|ed)?|along with|copy of|copies of|self[- ]attested|documents?|proof)\b",
    re.IGNORECASE,
)
_NEVER = re.compile(r"\b(?:never|do not share|don't share|fraud\w*|beware)\b", re.IGNORECASE)
_STEP = re.compile(
    r"\b(?:apply|application|register|registration|portal|online|submit|upload|verify|verification|"
    r"login|log in|fill)\b",
    re.IGNORECASE,
)
_DEADLINE = re.compile(
    r"\b(?:last date|deadline|on or before|before \d|within \d+ days|closing date|due date|by \d{1,2}(?:st|nd|rd|th)?\s+\w+)\b",
    re.IGNORECASE,
)


def get_application_guidance(ctx: ToolContext, args: GuidanceIn) -> GuidanceResult:
    """Required documents, application steps and deadlines, as quoted sentences."""
    if args.document_id:
        ctx.require_visible([args.document_id])
    items: List[GuidanceItem] = []
    seen: Set[str] = set()
    for p in args.evidence:
        for sentence in SENTENCE_BREAK.split(p.text or ""):
            sentence = sentence.strip()
            if not 15 <= len(sentence) <= 500 or sentence in seen:
                continue
            kind = ("deadline" if _DEADLINE.search(sentence) else
                    "document" if _DOC_ITEM.search(sentence) and _REQUIRED.search(sentence)
                    and not _NEVER.search(sentence) else
                    "step" if _STEP.search(sentence) else None)
            if kind:
                seen.add(sentence)
                items.append(GuidanceItem(kind=kind, text=sentence, clause_id=p.clause_id,
                                          document_id=p.document_id, version_id=p.version_id, page=p.page_start))
    return GuidanceResult(document_id=args.document_id, items=items[:20], evidence=args.evidence)


def compare_policy_versions(ctx: ToolContext, args: CompareVersionsIn) -> ComparisonResult:
    """The verified change table between two versions (latest two by default)."""
    from backend.app.comparison.api import collect_change_table
    from backend.app.comparison.service import ComparisonNotFound, InvalidComparison

    service = ctx.comparison_service
    base_id, new_id = args.base_version_id, args.compare_version_id
    doc_id, title = args.document_id, None
    if doc_id:
        ctx.require_visible([doc_id])
    if not (base_id and new_id):
        if not doc_id:
            raise ToolError("INVALID_ARGUMENTS", "A document or two version ids are needed.")
        options = service.options(include_single_version=True)
        doc = next((d for d in options.get("documents", []) if d.get("document_id") == doc_id), None)
        if doc is None:
            return ComparisonResult(status="not_found", document_id=doc_id,
                                    message="That document has no comparable versions stored.")
        title = doc.get("title")
        pairs = doc.get("pairs") or []
        if not pairs:
            return ComparisonResult(status="single_version", document_id=doc_id, title=title,
                                    message="Only one version of this document is stored, so there is "
                                            "nothing to compare yet. Add the newer issue as a new version.")
        chosen = _pick_pair(pairs, args.years)
        base_id, new_id = chosen["base_version_id"], chosen["compare_version_id"]
    try:
        table, base, target, _warnings = collect_change_table(
            service, base_id, new_id, hidden=ctx.hidden, profile=ctx.profile)
    except PermissionError:
        raise ToolError("DOCUMENT_NOT_FOUND", "No such version.") from None
    except (InvalidComparison, ComparisonNotFound) as exc:
        raise ToolError("INVALID_ARGUMENTS", str(exc)) from None
    rows = list(table.get("rows") or [])
    relevance_counts: Dict[str, int] = {}
    for row in rows:
        if row.get("tier") in ("important", "needs_review"):
            level = (row.get("relevance") or {}).get("level", "cannot_determine")
            relevance_counts[level] = relevance_counts.get(level, 0) + 1
    table = {**table, "relevance": relevance_counts}
    return ComparisonResult(
        status="compared", document_id=doc_id or target.get("document_id"), title=title or target.get("title"),
        base_version=base, compare_version=target, headline=str(table.get("headline") or ""),
        counts={k: v for k, v in table.items() if k in ("counts", "hidden", "considered", "tiers", "relevance")},
        rows=rows[: args.max_rows], rejected=len(table.get("rejected") or []),
    )


def _pick_pair(pairs: List[Dict[str, Any]], years: List[str]) -> Dict[str, Any]:
    """The pair the user named by year, else the newest consecutive pair.

    ``comparable_documents`` lists pairs newest first, so the first
    consecutive pair is "the latest version against the one before it".
    """
    def stamp(p: Dict[str, Any], side: str) -> str:
        return f"{p.get(side + '_label') or ''} {p.get(side + '_publication_date') or ''}"

    if years:
        for p in pairs:
            both = stamp(p, "base") + " " + stamp(p, "compare")
            if all(y in both for y in years) and (len(years) > 1 or p.get("consecutive")):
                return p
    return next((p for p in pairs if p.get("consecutive")), pairs[0])


def check_policy_updates(ctx: ToolContext, args: UpdatesIn) -> UpdatesResult:
    """The caller's Policy Watch follows and alerts. Nothing is fetched outside."""
    if not ctx.contact or ctx.watch_store is None:
        return UpdatesResult()
    follows = ctx.watch_store.follows(ctx.contact)
    alerts = ctx.watch_store.alerts(ctx.contact, limit=args.limit)
    if args.document_id:
        alerts = [a for a in alerts if a.get("document_id") == args.document_id]
    return UpdatesResult(follows=follows, alerts=alerts, unread=sum(1 for a in alerts if not a.get("read_at")))


def retrieve_user_profile(ctx: ToolContext, args: ProfileIn) -> ProfileResult:
    confirmed: Dict[str, str] = {}
    if ctx.contact and ctx.fact_store is not None:
        try:
            confirmed = dict(ctx.fact_store.confirmed(ctx.contact))
        except Exception:  # noqa: BLE001
            confirmed = {}
    return ProfileResult(signed_in=bool(ctx.contact), profile=dict(ctx.profile), confirmed_facts=confirmed)


def _squash(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "")).strip().lower()


def verify_citations(ctx: ToolContext, args: VerifyCitationsIn) -> VerificationResult:
    """Every citation against the stored clause, independently of the generator.

    A citation passes when its clause exists, is visible to the caller, its
    page lies inside the clause's page range, and its quote is a verbatim
    (whitespace-insensitive) substring of the clause text. Markers in the answer
    with no citation, and figures the evidence does not contain, are reported.
    """
    from rag_module.citation.grounding import check_figures
    from rag_module.citation.verifier import extract_markers

    stored = _stored_clauses(ctx, [str(c.get("clause_id") or "") for c in args.citations])
    checks: List[CitationCheck] = []
    for c in args.citations:
        clause_id = str(c.get("clause_id") or "")
        row = stored.get(clause_id)
        reason = ""
        if c.get("source_kind") == "external":
            ok = bool(c.get("source_url")) and bool(c.get("quote"))
            reason = "" if ok else "outside source without a URL or quote"
        elif row is None:
            ok, reason = False, "clause id does not exist"
        elif row["document_id"] in ctx.hidden or row["document_id"] != c.get("document_id"):
            ok, reason = False, "clause does not belong to the cited document"
        else:
            page = c.get("page_number") or c.get("page_start")
            in_range = page is None or row["page_start"] <= int(page) <= row["page_end"]
            quote = _squash(str(c.get("quote") or "")).rstrip(".… ")
            quoted = bool(quote) and quote in _squash(row["text"])
            ok = in_range and quoted
            reason = "" if ok else ("page outside the clause" if not in_range else "quote not found in the clause")
        checks.append(CitationCheck(marker=c.get("marker"), clause_id=clause_id, ok=ok, reason=reason))

    cited = {str(c.get("marker")) for c in args.citations if c.get("marker")}
    unknown = [m for m in extract_markers(args.answer) if m not in cited] if args.answer else []
    # Figures are checked against whole clauses, not the short quote windows.
    sources = ([str(c.get("quote") or "") for c in args.citations] + [p.text for p in args.evidence]
               + [r["text"] for r in stored.values()] + list(args.context_texts))
    figures = check_figures(args.answer, sources) if args.answer else None
    unsupported = list(getattr(figures, "unsupported", []) or []) if figures else []
    valid = sum(1 for c in checks if c.ok)
    problems = [f"{c.marker or c.clause_id}: {c.reason}" for c in checks if not c.ok]
    problems += [f"marker {m} has no citation" for m in unknown]
    problems += [f"figure {f} is not in the evidence" for f in unsupported]
    if not checks and not args.answer:
        status = "nothing_to_verify"
    elif not problems:
        status = "verified" if checks else "nothing_to_verify"
    elif valid:
        status = "partially_verified"
    else:
        status = "unverified"
    return VerificationResult(status=status, checked=len(checks), valid=valid, citation_checks=checks,
                              unsupported_figures=unsupported, unknown_markers=unknown, problems=problems)


def _stored_clauses(ctx: ToolContext, clause_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    ids = sorted({c for c in clause_ids if re.match(r"^CLS-\d+$", c)})
    if not ids:
        return {}
    from backend.app.db.engine import connection

    with connection(ctx.url) as conn:
        rows = conn.execute(
            text(
                "SELECT s.public_id, s.text, s.page_start, s.page_end, d.public_id AS document_id "
                "FROM segments s JOIN document_versions v ON v.id = s.version_id "
                "JOIN documents d ON d.id = v.document_id WHERE s.public_id = ANY(:ids)"
            ),
            {"ids": ids},
        ).mappings().all()
    return {r["public_id"]: dict(r) for r in rows}


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: Type[BaseModel]
    output_model: Type[BaseModel]
    fn: Callable[[ToolContext, Any], BaseModel]


TOOLS: Dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec("search_documents", "Find the caller's documents by title.", SearchDocumentsIn, DocumentsOut, search_documents),
        ToolSpec("search_schemes", "Official schemes in the curated registry.", SearchSchemesIn, SchemesOut, search_schemes),
        ToolSpec("retrieve_policy_evidence", "Hybrid retrieval over the caller's documents.", RetrieveEvidenceIn, EvidenceOut, retrieve_policy_evidence),
        ToolSpec("compare_policy_versions", "Verified change table between two versions.", CompareVersionsIn, ComparisonResult, compare_policy_versions),
        ToolSpec("evaluate_eligibility", "Deterministic eligibility verdicts with quotes.", EvaluateEligibilityIn, EligibilityResult, evaluate_eligibility),
        ToolSpec("get_application_guidance", "Documents, steps and deadlines quoted from evidence.", GuidanceIn, GuidanceResult, get_application_guidance),
        ToolSpec("check_policy_updates", "Policy Watch follows and alerts.", UpdatesIn, UpdatesResult, check_policy_updates),
        ToolSpec("retrieve_user_profile", "Signup profile and confirmed facts.", ProfileIn, ProfileResult, retrieve_user_profile),
        ToolSpec("verify_citations", "Check citations against the stored clauses.", VerifyCitationsIn, VerificationResult, verify_citations),
    )
}


def _register_impact_tools() -> None:
    """The policy-impact tools live in their own module; they join this one registry."""
    from backend.app.agents.impact_tools import IMPACT_TOOL_SPECS, Out

    for name, description, model, fn in IMPACT_TOOL_SPECS:
        TOOLS[name] = ToolSpec(name, description, model, Out, fn)


_register_impact_tools()


@dataclass
class ToolOutcome:
    ok: bool
    output: Optional[BaseModel] = None
    error_code: Optional[str] = None
    error: Optional[str] = None
    ms: float = 0.0


def call_tool(name: str, ctx: ToolContext, arguments: Dict[str, Any]) -> ToolOutcome:
    """Validate, run, time. Never raises: a failure is an outcome the agent reads."""
    started = time.perf_counter()
    spec = TOOLS.get(name)
    if spec is None:
        return ToolOutcome(False, error_code="UNKNOWN_TOOL", error=f"No tool named {name!r}.")
    try:
        args = spec.input_model.model_validate(arguments)
    except ValidationError as exc:
        outcome = ToolOutcome(False, error_code="INVALID_ARGUMENTS",
                              error="; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:3]))
    else:
        try:
            outcome = ToolOutcome(True, output=spec.fn(ctx, args))
        except ToolError as exc:
            outcome = ToolOutcome(False, error_code=exc.code, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - reported, logged, never raised
            logger.exception("tool %s failed", name)
            outcome = ToolOutcome(False, error_code="TOOL_FAILED", error=type(exc).__name__)
    outcome.ms = round((time.perf_counter() - started) * 1000, 1)
    ctx.calls.append({"tool": name, "ok": outcome.ok, "ms": outcome.ms, "error_code": outcome.error_code})
    logger.info("tool=%s ok=%s ms=%.1f", name, outcome.ok, outcome.ms)
    return outcome


def tool_catalog() -> List[Dict[str, Any]]:
    return [
        {"name": s.name, "description": s.description,
         "input_schema": s.input_model.model_json_schema(), "output": s.output_model.__name__}
        for s in TOOLS.values()
    ]
