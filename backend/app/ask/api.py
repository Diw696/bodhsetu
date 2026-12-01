"""The Ask router.

Mounted by ``backend/app/api/main.py`` under ``/api``, alongside health,
documents, search and compare — the convention ``library_search/api.py``
established and ``comparison/api.py`` followed. It reuses the existing
machinery rather than repeating it: ``api.errors.ApiError`` for the single
§12.1 error envelope, Pydantic for validation, and a dependency seam so the
routes can be tested with no database and no model.

Two endpoints, and deliberately no more:

* ``POST /api/ask`` — ask a question, get an answer with checked citations.
* ``GET /api/ask/status`` — whether Ask can answer at all, what retrieval
  components are live, and which generation provider is configured. The
  frontend reads this once on load so it can tell the user *before* they type
  that no model is configured, instead of after they wait for an answer.

**There is no endpoint that re-exposes retrieval on its own.**
``GET /api/search/clauses`` already does clause search, and a second ranked
clause endpoint would be two places defining what a clause hit looks like.
``POST /api/ask`` returns its retrieved passages inside the answer, which is
where they are useful.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, Request, status

from backend.app.api.dependencies import Repository, Settings, get_repository, get_settings
from backend.app.api.auth import get_ask_profile, get_first_name, link_document_owner
from backend.app.api.errors import ApiError
from backend.app.api.visibility import hidden_document_ids, viewer_contact
from backend.app.persona.chat import persona_turn
from backend.app.persona.repository import FactStore
from backend.app.api.schemas import ErrorResponse
from backend.app.ask.schemas import (
    AskRequest,
    AskResponse,
    AskStatusResponse,
    CitationOut,
    ImportSourceResponse,
    SchemeCard,
    PageSpanOut,
    PassageOut,
)
from backend.app.ask.conversation import classify, reply_for
from backend.app.ask.service import AskService, get_ask_service
from rag_module.core.models import RAGQuery, RAGResponse
from rag_module.personalization import describe_profile

logger = logging.getLogger("niyamsetu.ask.api")

__all__ = ["ask_router", "get_ask_service_dependency"]

ask_router = APIRouter(prefix="/ask", tags=["ask"])

ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Not found"},
    422: {"model": ErrorResponse, "description": "Validation error"},
    500: {"model": ErrorResponse, "description": "Internal error"},
}


def get_ask_service_dependency(
    repository: Repository = Depends(get_repository),
) -> AskService:
    """The shared Ask service. Overridden wholesale in tests."""
    return get_ask_service(repository)


@ask_router.post(
    "",
    response_model=AskResponse,
    summary="Ask a question and get an answer grounded in the stored documents",
    responses=ERROR_RESPONSES,
)
def ask(
    http_request: Request,
    request: AskRequest = Body(
        ...,
        openapi_examples={
            "factoid": {
                "summary": "A question with one clear answer in the corpus",
                "value": {
                    "question": "Which bank is the Lead Bank for the Old Delhi district?"
                },
            },
            "scoped": {
                "summary": "Restricted to one document",
                "value": {
                    "question": "What are the reporting requirements?",
                    "document_id": "DOC-0001",
                },
            },
        },
    ),
    service: AskService = Depends(get_ask_service_dependency),
) -> AskResponse:
    """Retrieve, generate and verify — then return all three.

    Every citation in the response was checked against the stored clause text
    before it was returned: ``verification_status`` says which check passed,
    and a citation that failed both is dropped rather than shown. A marker the
    model invented is stripped from the answer and reported in ``warnings``.

    ``generation_mode`` is the field to read before trusting the prose:
    ``llm`` means a configured language model wrote it; ``extractive`` means no
    model is configured and the answer is assembled verbatim out of the source
    clauses. The second is never presented as the first.
    """
    question = (request.question or "").strip()
    if not question:
        raise ApiError(
            "VALIDATION_ERROR",
            "A question is required.",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"field": "question"},
        )

    profile = (
        get_ask_profile(http_request)
        if request.personalize
        else {}
    )

    # Persona memory: facts stated here are proposed for saving, and "am I
    # eligible?" is decided by rules instead of by the model. A question about
    # one document is left to the document.
    contact = viewer_contact(http_request) if request.personalize else None
    turn = None
    if contact and not request.document_id and not request.version_id:
        turn = persona_turn(
            question, request.history, profile, contact,
            FactStore(getattr(service.repository, "url", None)),
        )
        if turn.kind is not None:
            return AskResponse(
                kind=turn.kind,
                question=question,
                answer=turn.answer,
                status="conversation",
                sufficient_evidence=False,
                generation_mode="rules" if turn.kind == "eligibility" else "none",
                retrieval_strategy="none",
                memory={"proposed": turn.proposed},
                eligibility=turn.eligibility,
                took_ms=0.0,
            )

    # Greetings, thanks, "what can you do" and "what suits me" are answered
    # here, from the profile and the curated registry -- not by searching the
    # documents for the word "hi". A question about one document never is.
    if not request.document_id and not request.version_id:
        kind = classify(question, profile)
        if kind is not None:
            reply = reply_for(kind, profile, get_first_name(http_request))
            return AskResponse(
                kind=reply.kind,
                question=question,
                answer=reply.answer,
                status="conversation",
                sufficient_evidence=False,
                generation_mode="none",
                retrieval_strategy="none",
                schemes=[SchemeCard(**card) for card in reply.schemes],
                suggested_questions=reply.suggested_questions,
                personalization={
                    "applied": bool(profile),
                    "summary": describe_profile(profile),
                    "fields": sorted(profile),
                },
                took_ms=0.0,
            )

    try:
        query = RAGQuery(
            user_profile=profile,
            use_external=request.external,
            hidden_document_ids=sorted(
                hidden_document_ids(
                    viewer_contact(http_request),
                    getattr(service.repository, "url", None),
                )
            ),
            question=question,
            history=[h.strip()[:1000] for h in request.history if h and h.strip()],
            document_ids=[request.document_id] if request.document_id else None,
            version_ids=[request.version_id] if request.version_id else None,
            segmentation_method=request.method,
            retrieval_strategy="hybrid",
            top_k=request.top_k,
        )
    except ValueError as exc:
        raise ApiError(
            "VALIDATION_ERROR",
            str(exc),
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        ) from None

    try:
        result = service.ask(query)
    except Exception as exc:  # noqa: BLE001
        # A failure in retrieval or generation must not leak a traceback to
        # the browser (§20). The full detail goes to the server log.
        logger.exception("ask: unhandled failure answering %r", question[:120])
        raise ApiError(
            "INTERNAL_ERROR",
            "The assistant could not answer that question because of an "
            "internal error. The detail is in the server log.",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        ) from None

    payload = _to_response(result, include_passages=request.include_passages)
    try:
        from backend.app.ask.evidence import enrich_citations

        clause_text, ranges = {}, {}
        for p in result.retrieved_passages:
            clause_text[p.segment.clause_id] = p.segment.text
            ranges[p.segment.clause_id] = [p.segment.page_start, p.segment.page_end]
        enrich_citations(payload.citations, payload.answer or "", clause_text,
                         getattr(service.repository, "url", None), ranges)
    except Exception as exc:  # noqa: BLE001 - the checks are additive; the answer stands
        logger.warning("ask: evidence checks skipped (%s)", type(exc).__name__)
    if turn is not None and turn.proposed:
        payload.memory = {"proposed": turn.proposed}
    return payload


@ask_router.post(
    "/sources/{source_id}/import",
    response_model=ImportSourceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add an official scheme document to the signed-in user's collection",
    responses=ERROR_RESPONSES,
)
def import_source(
    source_id: str,
    http_request: Request,
    settings: Settings = Depends(get_settings),
    repository: Repository = Depends(get_repository),
) -> ImportSourceResponse:
    """Download a registry document from its official site and ingest it.

    The same extraction, cleaning, segmentation and storage as an upload, with
    the official URL and today's date recorded as its provenance. Only ids in
    the curated registry are accepted, so this cannot be pointed at an
    arbitrary address. The document becomes the caller's own; a second account
    importing the same file shares the one stored copy.
    """
    from datetime import date

    from backend.app.api.ingestion import IngestionRequest, ingest_pdf_bytes
    from rag_module.external.fetch import ExternalFetchError, fetch_pdf_bytes
    from rag_module.external.registry import OFFICIAL_SOURCES

    owner = viewer_contact(http_request)
    if not owner:
        raise ApiError(
            "AUTH_REQUIRED",
            "Sign in to add documents to your collection.",
            status.HTTP_401_UNAUTHORIZED,
        )
    source = next((src for src in OFFICIAL_SOURCES if src["id"] == source_id), None)
    if source is None:
        raise ApiError(
            "SOURCE_NOT_FOUND",
            f"No official source with id {source_id!r}.",
            status.HTTP_404_NOT_FOUND,
        )
    try:
        content = fetch_pdf_bytes(str(source["url"]))
    except ExternalFetchError as exc:
        raise ApiError(
            "SOURCE_UNAVAILABLE",
            f"The official site could not be read right now ({exc}). You can open "
            "the link, download the PDF yourself and add it through Add Document.",
            status.HTTP_502_BAD_GATEWAY,
        ) from None

    result = ingest_pdf_bytes(
        IngestionRequest(
            filename=f"{source_id}.pdf",
            content=content,
            title=str(source["title"]),
            document_group=f"official-{source_id}",
            version_label=str(source["as_of"])[:60],
            issuing_department=str(source["publisher"]),
            document_type="guideline",
            source_url=str(source["url"]),
            retrieved_at=date.today().isoformat(),
        ),
        processed_dir=settings.processed_dir,
        raw_dir=settings.raw_dir,
        url=repository.url,
        max_file_size_bytes=settings.max_upload_bytes,
    )
    outcome = result.outcome
    if not outcome.document_public_id:
        raise ApiError(
            "EXTRACTION_FAILED",
            outcome.message or "The document could not be processed.",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    link_document_owner(owner, outcome.document_public_id, repository.url)
    already = outcome.status == "skipped_duplicate"
    return ImportSourceResponse(
        status="already_present" if already else "ingested",
        document_id=outcome.document_public_id,
        version_id=outcome.version_public_id,
        title=str(source["title"]),
        page_count=result.page_count,
        message=(
            "Added to your documents. Ask me anything about it."
            if not already
            else "This document was already stored; it is now in your documents too."
        ),
    )


@ask_router.get(
    "/status",
    response_model=AskStatusResponse,
    summary="Whether Ask can answer, and what it is configured with",
)
def ask_status(
    service: AskService = Depends(get_ask_service_dependency),
) -> AskStatusResponse:
    """Corpus size, retrieval components and generation provider.

    Read by the Ask page on load so the user is told up front when no language
    model is configured, rather than discovering it after asking. The API key
    itself is never in this payload — only whether one is present.
    """
    state = service.state()
    return AskStatusResponse(
        ready=state.ready,
        corpus=state.corpus,
        retrieval=state.retrieval,
        generation=state.generation,
        build_ms=state.build_ms,
        error=state.error,
    )


# --------------------------------------------------------------------------- #
# Mapping
# --------------------------------------------------------------------------- #


def _to_response(result: RAGResponse, *, include_passages: bool) -> AskResponse:
    """Map the RAG module's response onto the API's shape.

    The mapping is where the two worlds meet, and it is the only place that
    knows both. ``rag_module`` keeps its own dataclasses and never imports
    Pydantic or FastAPI; the API keeps its public shape stable even if the
    module's internals move.
    """
    metadata: Dict[str, Any] = result.metadata or {}
    generation = metadata.get("generation") or {}
    retrieval = metadata.get("retrieval") or {}
    fusion: Dict[str, Any] = metadata.get("fusion") or {}

    titles: Dict[str, str] = {}
    corpus = metadata.get("corpus") or {}
    # Document titles ride along on the passages themselves below; the corpus
    # summary carries only counts, so nothing here needs a second lookup.

    cited_clause_ids = {c.clause_id for c in result.citations}

    # Which passages made it into the model's context, and under which marker.
    context_info = metadata.get("context") or {}
    marker_by_clause: Dict[str, str] = {}
    for marker, clause_id in (context_info.get("markers") or {}).items():
        marker_by_clause[str(clause_id)] = str(marker)

    passages: List[PassageOut] = []
    if include_passages:
        for passage in result.retrieved_passages:
            segment = passage.segment
            detail = fusion.get(passage.clause_id) or {}
            passages.append(
                PassageOut(
                    clause_id=segment.clause_id,
                    document_id=segment.document_id,
                    version_id=segment.version_id,
                    document_title=segment.metadata.get("document_title"),
                    clause_number=segment.clause_number,
                    heading=segment.heading,
                    segment_type=segment.segment_type,
                    text=segment.text,
                    page_start=segment.page_start,
                    page_end=segment.page_end,
                    pages=[
                        PageSpanOut(
                            page_number=p.page_number,
                            char_start=p.char_start,
                            char_end=p.char_end,
                        )
                        for p in segment.pages
                    ],
                    score=passage.score,
                    rank=passage.rank,
                    retrieval_method=passage.retrieval_method,
                    component_ranks={
                        str(k): int(v)
                        for k, v in (detail.get("component_ranks") or {}).items()
                    },
                    marker=segment.metadata.get("marker")
                    or marker_by_clause.get(segment.clause_id),
                    cited=segment.clause_id in cited_clause_ids,
                    **_external_fields(segment),
                )
            )

    citations: List[CitationOut] = []
    for citation in result.citations:
        char_start, char_end = (
            citation.char_offset if citation.char_offset else (None, None)
        )
        citations.append(
            CitationOut(
                document_id=citation.document_id,
                version_id=citation.version_id,
                clause_id=citation.clause_id,
                document_title=_title_for(result, citation.document_id),
                clause_number=_clause_number_for(result, citation.clause_id),
                heading=_heading_for(result, citation.clause_id),
                page_start=citation.page_start,
                page_end=citation.page_end,
                page_number=citation.page_number,
                char_start=char_start,
                char_end=char_end,
                quote=citation.quote,
                verification_status=citation.verification_status,
                quote_truncated=_quote_truncated(result, citation.clause_id, citation.quote),
                marker=citation.marker or marker_by_clause.get(citation.clause_id),
                **_external_fields(_segment_for(result, citation.clause_id)),
            )
        )

    return AskResponse(
        question=result.query,
        answer=result.answer,
        status=str(metadata.get("status") or "answered"),
        sufficient_evidence=result.sufficient_evidence,
        generation_mode=str(generation.get("mode") or "none"),
        generation_provider=generation.get("provider"),
        generation_model=generation.get("model"),
        retrieval_strategy=result.retrieval_strategy,
        retrieval_components=list(retrieval.get("components") or []),
        citations=citations,
        passages=passages,
        warnings=list(metadata.get("warnings") or []),
        conversation=dict(metadata.get("conversation") or {}),
        personalization=dict(metadata.get("personalization") or {}),
        external=dict(metadata.get("external") or {}),
        took_ms=float(result.latency_ms or 0.0),
        diagnostics={
            "sufficiency": metadata.get("sufficiency"),
            "context": {
                key: value
                for key, value in (metadata.get("context") or {}).items()
                if key != "markers"
            },
            "citation_report": metadata.get("citation_report"),
            "figure_check": metadata.get("figure_check"),
            "corpus": corpus,
            "generation": {
                key: generation.get(key)
                for key in ("latency_ms", "prompt_tokens", "completion_tokens")
            },
        },
    )


def _external_fields(segment) -> Dict[str, Any]:
    """Where an outside passage came from. Empty for a stored clause."""
    meta = (segment.metadata if segment is not None else None) or {}
    if meta.get("source_kind") != "external":
        return {}
    return {
        "source_kind": "external",
        "authority": meta.get("authority"),
        "source_url": meta.get("source_url"),
        "publisher": meta.get("publisher"),
        "as_of": meta.get("as_of"),
        "accessed_at": meta.get("accessed_at"),
    }


def _quote_truncated(result: RAGResponse, clause_id: str, quote: str) -> bool:
    """Whether the cited clause continues past the quote."""
    segment = _segment_for(result, clause_id)
    if segment is None:
        return False
    return len((segment.text or '').strip()) > len(quote)


def _segment_for(result: RAGResponse, clause_id: str):
    for passage in result.retrieved_passages:
        if passage.clause_id == clause_id:
            return passage.segment
    return None


def _title_for(result: RAGResponse, document_id: str) -> Optional[str]:
    for passage in result.retrieved_passages:
        if passage.document_id == document_id:
            title = passage.segment.metadata.get("document_title")
            if title:
                return str(title)
    return None


def _clause_number_for(result: RAGResponse, clause_id: str) -> Optional[str]:
    segment = _segment_for(result, clause_id)
    return segment.clause_number if segment else None


def _heading_for(result: RAGResponse, clause_id: str) -> Optional[str]:
    segment = _segment_for(result, clause_id)
    return segment.heading if segment else None
