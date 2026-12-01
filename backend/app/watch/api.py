"""``/api/watch``: follow documents, run the agents, read alerts. Signed in only."""

from __future__ import annotations

import logging
import os
from urllib.parse import urlparse
from datetime import date
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.auth import get_ask_profile
from backend.app.api.dependencies import Repository, Settings, get_repository, get_settings
from backend.app.api.errors import ApiError
from backend.app.api.visibility import can_modify, can_see, hidden_document_ids
from backend.app.persona.api import require_contact
from backend.app.watch.agents import AGENTS, WatchJob
from backend.app.watch.repository import WatchStore
from backend.app.watch.service import describe_document, start_run

logger = logging.getLogger("niyamsetu.watch")

__all__ = ["watch_router"]

watch_router = APIRouter(prefix="/watch", tags=["watch"])


def _unavailable(exc: Exception) -> ApiError:
    logger.warning("policy watch unavailable (%s)", type(exc).__name__)
    return ApiError("INTERNAL_ERROR", "Policy Watch is unavailable. Has the database migration been run?",
                    status.HTTP_503_SERVICE_UNAVAILABLE)


def _visible_or_404(document_id: str, contact: str, url: Optional[str]) -> None:
    if not can_see(document_id, contact, url):
        raise ApiError("DOCUMENT_NOT_FOUND", f"No document with id {document_id}.",
                       status.HTTP_404_NOT_FOUND)


def _summary(document_id: str, contact: str, url: Optional[str]) -> Optional[Dict[str, Any]]:
    try:
        document = describe_document(document_id, url)
    except LookupError:
        return None
    versions = document["versions"]
    source = document["source_url"]
    return {"document_id": document_id, "title": document["title"], "version_count": len(versions),
            "current_version": versions[0]["version_id"] if versions else None,
            "current_date": versions[0]["publication_date"] if versions else None,
            "category": document.get("document_type") or None,
            "department": document.get("department") or None,
            "has_official_source": bool(source),
            # Plain monitoring status: only an allowlisted official address is
            # checked automatically. Never claim a check that does not happen.
            "monitoring": "automatic" if source and _interval_hours() > 0 else
                          "official_source_manual" if source else "manual",
            "source_host": urlparse(source).hostname if source else None,
            "can_add_issue": can_modify(document_id, contact, url)}


def _interval_hours() -> float:
    try:
        return float(os.environ.get("NIYAMSETU_WATCH_INTERVAL_HOURS", "0") or 0)
    except ValueError:
        return 0.0


def _why_relevant(title: str, profile: Dict[str, str]) -> Optional[str]:
    """'About farmers, like you' -- from the title's words and the signup occupation."""
    from backend.app.impact.lexicon import find_groups, label_of, occupation_groups
    from rag_module.personalization import occupation_key

    if not profile.get("primary_occupation"):
        return None
    mine = set(occupation_groups(occupation_key(profile)))
    named = [k for k, _, inter in find_groups(title or "") if not inter and k in mine]
    return f"About {label_of(named[0]).lower()}, like you" if named else None


@watch_router.get("", summary="Followed documents, alerts and recent runs")
def overview(request: Request, repository: Repository = Depends(get_repository)) -> Dict[str, Any]:
    contact = require_contact(request)
    url = getattr(repository, "url", None)
    store = WatchStore(url)
    try:
        hidden = hidden_document_ids(contact, url)
        followed = []
        for row in store.follows(contact):
            if row["document_public_id"] in hidden:
                continue
            item = _summary(row["document_public_id"], contact, url)
            if item:
                followed.append({**item, "last_checked_at": row["last_checked_at"]})
        taken = {f["document_id"] for f in followed}
        listing = repository.list_documents(limit=100, offset=0, sort="public_id")
        profile = get_ask_profile(request)
        available = [{"document_id": d["document_id"], "title": d.get("title"),
                      "category": d.get("document_type"), "department": d.get("department"),
                      "version_count": d.get("version_count"),
                      "why": _why_relevant(f"{d.get('title') or ''} {d.get('department') or ''}", profile)}
                     for d in listing.get("items", [])
                     if d["document_id"] not in hidden and d["document_id"] not in taken]
        available.sort(key=lambda d: d["why"] is None)
        alerts = [a for a in store.alerts(contact) if a["document_public_id"] not in hidden]
        return {"agents": list(AGENTS), "following": followed, "available": available,
                "check_interval_hours": _interval_hours(),
                "alerts": alerts, "unread": sum(1 for a in alerts if not a["read_at"]),
                "runs": store.runs(contact)}
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc


class FollowIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(..., max_length=40)


@watch_router.post("/follow", summary="Follow a document (opt in to alerts)")
def follow(body: FollowIn, request: Request, repository: Repository = Depends(get_repository)) -> Dict[str, Any]:
    contact = require_contact(request)
    url = getattr(repository, "url", None)
    _visible_or_404(body.document_id, contact, url)
    if _summary(body.document_id, contact, url) is None:
        raise ApiError("DOCUMENT_NOT_FOUND", f"No document with id {body.document_id}.",
                       status.HTTP_404_NOT_FOUND)
    WatchStore(url).follow(contact, body.document_id)
    return {"following": body.document_id}


@watch_router.delete("/follow/{document_id}", summary="Stop following a document")
def unfollow(document_id: str, request: Request, repository: Repository = Depends(get_repository)) -> Dict[str, Any]:
    contact = require_contact(request)
    WatchStore(getattr(repository, "url", None)).unfollow(contact, document_id)
    return {"unfollowed": document_id}


@watch_router.post("/{document_id}/new-issue", status_code=status.HTTP_202_ACCEPTED,
                   summary="A new issue has arrived: run the agents on it")
async def new_issue(
    document_id: str,
    request: Request,
    file: UploadFile = File(...),
    publication_date: str = Form(..., description="When this issue was published, YYYY-MM-DD."),
    explain: bool = Form(True),
    repository: Repository = Depends(get_repository),
    settings: Settings = Depends(get_settings),
) -> Dict[str, Any]:
    contact = require_contact(request)
    url = getattr(repository, "url", None)
    _visible_or_404(document_id, contact, url)
    if not can_modify(document_id, contact, url):
        raise ApiError("FORBIDDEN", "Only an owner of this document can add a new issue to it.",
                       status.HTTP_403_FORBIDDEN)
    try:
        date.fromisoformat(publication_date)
    except ValueError:
        raise ApiError("VALIDATION_ERROR", "publication_date must be YYYY-MM-DD.",
                       status.HTTP_422_UNPROCESSABLE_CONTENT, {"field": "publication_date"}) from None
    content = await file.read(settings.max_upload_bytes + 1)
    if len(content) > settings.max_upload_bytes:
        raise ApiError("FILE_TOO_LARGE", "That file is larger than the upload limit.",
                       status.HTTP_413_CONTENT_TOO_LARGE)
    if not content.startswith(b"%PDF"):
        raise ApiError("UNSUPPORTED_FILE_TYPE", "Only PDF files can be added.",
                       status.HTTP_415_UNSUPPORTED_MEDIA_TYPE)
    try:
        WatchStore(url).follow(contact, document_id)
        run_id = start_run(
            WatchJob(contact=contact, document_id=document_id, trigger="upload", content=content,
                     filename=file.filename or "new-issue.pdf", publication_date=publication_date,
                     explain=explain),
            settings, url)
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
    return {"run_id": run_id}


@watch_router.post("/{document_id}/check", status_code=status.HTTP_202_ACCEPTED,
                   summary="Check the document's official address for a new issue")
def check_source(
    document_id: str, request: Request,
    repository: Repository = Depends(get_repository), settings: Settings = Depends(get_settings),
) -> Dict[str, Any]:
    contact = require_contact(request)
    url = getattr(repository, "url", None)
    _visible_or_404(document_id, contact, url)
    store = WatchStore(url)
    if document_id not in {f["document_public_id"] for f in store.follows(contact)}:
        raise ApiError("VALIDATION_ERROR", "Follow this document before checking it.",
                       status.HTTP_422_UNPROCESSABLE_CONTENT)
    summary = _summary(document_id, contact, url)
    if not summary or not summary["has_official_source"]:
        raise ApiError("VALIDATION_ERROR",
                       "This document has no official source address on the permitted list. "
                       "Upload the new issue instead.", status.HTTP_422_UNPROCESSABLE_CONTENT)
    run_id = start_run(WatchJob(contact=contact, document_id=document_id, trigger="source_check"),
                       settings, url)
    return {"run_id": run_id}


@watch_router.get("/runs/{run_id}", summary="One run's agent trace, as it happens")
def run_detail(run_id: int, request: Request, repository: Repository = Depends(get_repository)) -> Dict[str, Any]:
    contact = require_contact(request)
    run = WatchStore(getattr(repository, "url", None)).run(contact, run_id)
    if run is None:
        raise ApiError("NOT_FOUND", "No such run.", status.HTTP_404_NOT_FOUND)
    return run


@watch_router.post("/alerts/{alert_id}/read", summary="Mark an alert as read")
def read_alert(alert_id: int, request: Request, repository: Repository = Depends(get_repository)) -> Dict[str, Any]:
    contact = require_contact(request)
    return {"read": WatchStore(getattr(repository, "url", None)).mark_read(contact, alert_id)}
