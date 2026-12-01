"""The six endpoints.

All six are thin: validate the query, call the repository or the ingestion
service, return the payload. There is no business logic here, because any
logic in a route is logic the CLI path does not share.

Routers are grouped in one module because together they are ~250 lines of
declarations. The services they call live in their own modules, which is where
the separation that matters actually is.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile, status
from sqlalchemy import text

from backend.app.api.auth import link_document_owner
from backend.app.api.visibility import (
    can_modify,
    can_see,
    hidden_document_ids,
    viewer_contact,
)
from backend.app.api.dependencies import (
    Repository,
    Settings,
    get_database_status,
    get_repository,
    get_settings,
)
from backend.app.api.errors import ApiError
from backend.app.api.ingestion import IngestionRequest, ingest_pdf_bytes
from backend.app.api.schemas import (
    ClauseListResponse,
    DocumentDetail,
    DocumentListResponse,
    ErrorResponse,
    HealthResponse,
    IngestResponse,
    PageListResponse,
)
from backend.app.db.delete import delete_document_by_id
from backend.app.db.engine import connection

__all__ = ["health_router", "documents_router"]

#: Reused on every documented route so Swagger shows the real error shape.
ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Not found"},
    422: {"model": ErrorResponse, "description": "Validation or processing failure"},
    500: {"model": ErrorResponse, "description": "Internal error"},
}

health_router = APIRouter(tags=["health"])
documents_router = APIRouter(prefix="/documents", tags=["documents"])


# --------------------------------------------------------------------------- #
# Health
# --------------------------------------------------------------------------- #


@health_router.get(
    "/health",
    response_model=HealthResponse,
    summary="Liveness and database reachability",
)
def health(
    response: Response,
    settings: Settings = Depends(get_settings),
    # Injected rather than called directly: a route that calls its collaborator
    # cannot have that collaborator replaced, which would make the
    # database-down branch untestable without a broken database.
    database: str = Depends(get_database_status),
) -> HealthResponse:
    """Report process health and database health **separately**.

    Returns 200 when both are fine and **503** when the database is
    unreachable. The API still answers in that state -- which is why ``status``
    becomes ``degraded`` rather than disappearing -- but it cannot serve a
    document, so reporting a flat ``ok`` would be a false green light.
    """
    if database != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(
        status="ok" if database == "ok" else "degraded",
        database=database,  # type: ignore[arg-type]
        version=settings.api_version,
    )


# --------------------------------------------------------------------------- #
# Ingestion
# --------------------------------------------------------------------------- #


@documents_router.post(
    "/ingest",
    response_model=IngestResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a PDF and ingest it as a document version",
    responses={
        **ERROR_RESPONSES,
        409: {"model": ErrorResponse, "description": "Conflicts with existing data"},
        413: {"model": ErrorResponse, "description": "File too large"},
        415: {"model": ErrorResponse, "description": "Not a PDF"},
    },
)
async def ingest(
    request: Request,
    response: Response,
    file: UploadFile = File(..., description="The source PDF."),
    title: str = Form(..., min_length=1, description="Document title."),
    document_group: str = Form(
        ...,
        min_length=1,
        description=(
            "Which logical document this version belongs to. A HUMAN decides "
            "this (D-9); it is never inferred from title similarity. Reusing "
            "an existing group attaches this upload as a new version of that "
            "document."
        ),
    ),
    version_label: Optional[str] = Form(None),
    issuing_department: Optional[str] = Form(None),
    document_type: Optional[str] = Form(None),
    reference_no: Optional[str] = Form(None),
    publication_date: Optional[str] = Form(None),
    source_url: Optional[str] = Form(None),
    retrieved_at: Optional[str] = Form(None),
    user_contact: Optional[str] = Form(
        None, description="Ignored: the owner is the signed-in account. Kept so old clients still work."
    ),
    settings: Settings = Depends(get_settings),
    repository: Repository = Depends(get_repository),
) -> IngestResponse:
    """Extract, clean, segment and store one PDF, in one transaction.

    Synchronous (D-5): for a 10-40 page text PDF this is seconds, and the
    response stays meaningful. ``ingestion_jobs`` already exists in the schema
    so moving to a background task later is additive.

    A re-upload of a file already present is **not** an error -- it returns
    ``status="skipped_duplicate"`` and changes nothing. A file that conflicts
    with existing data (same id, different bytes) is a 409 and also changes
    nothing; it is never overwritten.
    """
    content = await file.read()
    if not content:
        raise ApiError(
            "EMPTY_FILE",
            "The uploaded file is empty.",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if len(content) > settings.max_upload_bytes:
        # Checked before touching the disk. validate_pdf_file checks again on
        # the staged file; this one keeps an oversized body from being written
        # out at all.
        raise ApiError(
            "FILE_TOO_LARGE",
            f"File exceeds the {settings.max_upload_bytes} byte limit.",
            status.HTTP_413_CONTENT_TOO_LARGE,
            {"limit_bytes": settings.max_upload_bytes, "received_bytes": len(content)},
        )

    result = ingest_pdf_bytes(
        IngestionRequest(
            filename=file.filename or "upload.pdf",
            content=content,
            title=title,
            document_group=document_group,
            version_label=version_label,
            issuing_department=issuing_department,
            document_type=document_type,
            reference_no=reference_no,
            publication_date=publication_date,
            source_url=source_url,
            retrieved_at=retrieved_at,
        ),
        processed_dir=settings.processed_dir,
        raw_dir=settings.raw_dir,
        url=repository.url,
        max_file_size_bytes=settings.max_upload_bytes,
    )

    outcome = result.outcome
    if outcome.status == "skipped_duplicate":
        # 200, not 201: nothing was created. The distinction matters to a
        # client deciding whether it just added to the corpus.
        response.status_code = status.HTTP_200_OK

    # The owner is whoever is signed in. The form field is no longer trusted:
    # it let any caller file a document under any account.
    owner = viewer_contact(request)
    if owner and outcome.document_public_id:
        link_document_owner(owner, outcome.document_public_id, repository.url)
    if outcome.document_public_id:
        from backend.app.supervisor.audit import record_event

        record_event("document_uploaded", owner, repository.url, document_id=outcome.document_public_id,
                     version_id=outcome.version_public_id, status=outcome.status, pages=result.page_count)

    return IngestResponse(
        status=outcome.status,  # type: ignore[arg-type]
        document_id=outcome.document_public_id,
        version_id=outcome.version_public_id,
        checksum=result.checksum,
        page_count=result.page_count,
        segment_counts=dict(outcome.segments),
        segment_total=outcome.total_segments,
        removed_lines=outcome.removed_lines,
        extraction_status=result.extraction_status,
        offset_basis=result.offset_basis,
        warnings=result.warnings,
        message=outcome.message,
    )


# --------------------------------------------------------------------------- #
# Retrieval
# --------------------------------------------------------------------------- #


@documents_router.get(
    "",
    response_model=DocumentListResponse,
    summary="List documents",
    responses=ERROR_RESPONSES,
)
def list_documents(
    request: Request,
    q: Optional[str] = Query(None, description="Substring of title or reference no."),
    department: Optional[str] = Query(
        None, description="Exact match. Pass 'null' for documents with none stated."
    ),
    document_type: Optional[str] = Query(None),
    date_from: Optional[str] = Query(
        None, description="ISO date. Matches documents with any version on or after it."
    ),
    date_to: Optional[str] = Query(None, description="ISO date, inclusive."),
    sort: str = Query(
        "public_id",
        pattern="^(public_id|title|title_desc|date_desc|date_asc|recent)$",
        description="Every order tie-breaks on document_id, so pagination is stable.",
    ),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    repository: Repository = Depends(get_repository),
) -> DocumentListResponse:
    """Paginated document list with per-document version counts.

    Returns metadata only -- no page text and no segments. The counts come
    from an aggregate, so listing a 37-page document costs the same as listing
    a 2-page one.

    ``date_from``, ``date_to`` and ``sort`` were added for the Library view.
    They are additive (§12.4): omitting them reproduces the original
    behaviour exactly, so no existing consumer is affected. The Library UI
    browses through this endpoint rather than a second listing of its own.
    """
    _check_iso_dates(date_from, date_to)
    payload = repository.list_documents(
        q=q,
        department=department,
        document_type=document_type,
        date_from=date_from,
        date_to=date_to,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    # Visibility is applied in Python over the page the repository returned
    # only when owners exist; the repository has no notion of accounts.
    hidden = hidden_document_ids(viewer_contact(request), repository.url)
    if hidden:
        everything = repository.list_documents(
            q=q,
            department=department,
            document_type=document_type,
            date_from=date_from,
            date_to=date_to,
            sort=sort,
            limit=100000,
            offset=0,
        )
        items = [i for i in everything.get("items", []) if i["document_id"] not in hidden]
        return DocumentListResponse(
            total=len(items), limit=limit, offset=offset, items=items[offset : offset + limit]
        )
    return DocumentListResponse(**payload)


def _check_iso_dates(date_from: Optional[str], date_to: Optional[str]) -> None:
    """Reject a malformed date here rather than letting SQL raise.

    An unparseable date reaching PostgreSQL is a ``DataError``, which the
    catch-all handler turns into a 500 -- an internal error for what is
    plainly a bad request.
    """
    from datetime import date as _date

    for name, value in (("date_from", date_from), ("date_to", date_to)):
        if value is None:
            continue
        try:
            _date.fromisoformat(value)
        except ValueError:
            raise ApiError(
                "VALIDATION_ERROR",
                f"{name} must be an ISO-8601 date (YYYY-MM-DD), got {value!r}.",
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                {name: value},
            ) from None
    if date_from and date_to and date_from > date_to:
        raise ApiError(
            "VALIDATION_ERROR",
            "date_from must not be later than date_to.",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"date_from": date_from, "date_to": date_to},
        )


@documents_router.get(
    "/{document_id}",
    response_model=DocumentDetail,
    summary="Document metadata and all its versions",
    responses=ERROR_RESPONSES,
)
def get_document(
    request: Request,
    document_id: str,
    repository: Repository = Depends(get_repository),
) -> DocumentDetail:
    """Metadata plus every version, newest first.

    Each version carries its checksum, extraction status, extraction tool,
    offset basis, processing warnings and per-method segment counts -- enough
    for a consumer to decide whether to trust it before fetching any text.
    """
    if not can_see(document_id, viewer_contact(request), repository.url):
        raise ApiError(
            "DOCUMENT_NOT_FOUND",
            f"Document '{document_id}' was not found for the current user.",
            status.HTTP_404_NOT_FOUND,
        )
    return DocumentDetail(**repository.get_document(document_id))


@documents_router.get(
    "/{document_id}/pages",
    response_model=PageListResponse,
    summary="Page text for a version",
    responses=ERROR_RESPONSES,
)
def get_pages(
    request: Request,
    document_id: str,
    version_id: Optional[str] = Query(
        None, description="Defaults to the latest version with extraction_status='ok'."
    ),
    page_from: Optional[int] = Query(None, ge=1),
    page_to: Optional[int] = Query(None, ge=1),
    text: str = Query(
        "normalized",
        pattern="^(normalized|raw|cleaned|both)$",
        description=(
            "Which text to return. 'raw' is the extractor's verbatim output; "
            "'normalized' is the offset basis; 'cleaned' has running "
            "headers/footers removed."
        ),
    ),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    repository: Repository = Depends(get_repository),
) -> PageListResponse:
    """Pages for one version, paginated.

    ``page_from``/``page_to`` filter by printed position; ``limit``/``offset``
    paginate the filtered result. Both exist because they answer different
    questions -- "pages 3-5 of this document" and "the next 50 pages".
    """
    if not can_see(document_id, viewer_contact(request), repository.url):
        raise ApiError(
            "DOCUMENT_NOT_FOUND",
            f"Document '{document_id}' was not found for the current user.",
            status.HTTP_404_NOT_FOUND,
        )
    if page_from is not None and page_to is not None and page_to < page_from:
        raise ApiError(
            "VALIDATION_ERROR",
            "page_to must be greater than or equal to page_from.",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"page_from": page_from, "page_to": page_to},
        )

    payload = repository.get_pages(
        document_id,
        version_public_id=version_id,
        page_from=page_from,
        page_to=page_to,
        text_variant=text,
    )
    items = payload["items"]
    total = len(items)
    window = items[offset : offset + limit]
    return PageListResponse(
        document_id=payload["document_id"],
        version_id=payload["version_id"],
        offset_basis=payload["offset_basis"],
        page_count=payload["page_count"],
        total=total,
        limit=limit,
        offset=offset,
        items=window,
    )


@documents_router.get(
    "/{document_id}/clauses",
    response_model=ClauseListResponse,
    summary="Clauses or paragraphs for a version, with page provenance",
    responses=ERROR_RESPONSES,
)
def get_clauses(
    request: Request,
    document_id: str,
    version_id: Optional[str] = Query(None),
    method: str = Query(
        "clause_aware",
        pattern="^(clause_aware|paragraph)$",
        description="Both methods are stored for every version.",
    ),
    segment_type: Optional[str] = Query(
        None,
        description="Filter by type: clause, paragraph, heading, annexure, preamble, unclassified.",
    ),
    page_from: Optional[int] = Query(None, ge=1),
    page_to: Optional[int] = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    repository: Repository = Depends(get_repository),
) -> ClauseListResponse:
    """Segments for one version under one method.

    Every item carries its full page provenance: ``page_start``/``page_end``
    for citation, and a ``pages`` array with one entry per page the segment
    touches, each with the character range. A clause spanning pages 3-4
    arrives with **both** pages, never collapsed onto one.

    ``offset_basis`` on the response names which page text those character
    ranges index into. It is ``normalized_text`` (D-11), and a consumer that
    slices a different field will get the wrong span.
    """
    if not can_see(document_id, viewer_contact(request), repository.url):
        raise ApiError(
            "DOCUMENT_NOT_FOUND",
            f"Document '{document_id}' was not found for the current user.",
            status.HTTP_404_NOT_FOUND,
        )
    if page_from is not None and page_to is not None and page_to < page_from:
        raise ApiError(
            "VALIDATION_ERROR",
            "page_to must be greater than or equal to page_from.",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"page_from": page_from, "page_to": page_to},
        )

    if segment_type is None:
        payload = repository.get_segments(
            document_id,
            version_public_id=version_id,
            method=method,
            page_from=page_from,
            page_to=page_to,
            limit=limit,
            offset=offset,
        )
        return ClauseListResponse(**payload)

    # Type filtering is not a repository capability, so it is done here over
    # the full method result and then paginated. Honest about the cost: this
    # reads every segment of the version (254 at most in the current corpus).
    # Pushing it into SQL is the right fix if the corpus grows; inventing a
    # repository function for it now would mean a second place defining the
    # clause payload.
    everything = repository.get_segments(
        document_id,
        version_public_id=version_id,
        method=method,
        page_from=page_from,
        page_to=page_to,
        limit=100,
        offset=0,
    )
    matching = [
        item for item in everything["items"] if item["segment_type"] == segment_type
    ]
    return ClauseListResponse(
        document_id=everything["document_id"],
        version_id=everything["version_id"],
        segmentation_method=everything["segmentation_method"],
        offset_basis=everything["offset_basis"],
        total=len(matching),
        limit=limit,
        offset=offset,
        items=matching[offset : offset + limit],
    )


@documents_router.delete(
    "/{document_id}",
    summary="Delete a document and all its versions from the database",
    responses=ERROR_RESPONSES,
    include_in_schema=False,
)
def delete_document(
    request: Request,
    document_id: str,
    repository: Repository = Depends(get_repository),
) -> Dict[str, Any]:
    """Delete a document and its associated versions and segments completely."""
    if not can_modify(document_id, viewer_contact(request), repository.url):
        raise ApiError(
            "FORBIDDEN",
            f"Document '{document_id}' is not owned by the current user.",
            status.HTTP_403_FORBIDDEN,
        )
    success = delete_document_by_id(document_id, repository.url)
    if not success:
        raise ApiError(
            "NOT_FOUND",
            f"Document '{document_id}' was not found.",
            status.HTTP_404_NOT_FOUND,
        )
    return {
        "success": True,
        "message": f"Document '{document_id}' deleted successfully.",
        "document_id": document_id,
    }

