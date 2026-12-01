"""The discovery router.

* ``GET  /api/discover?q=``        search official sources (registry + government-restricted web search)
* ``POST /api/discover/verify``    fetch one official URL and check it is a real, readable document
* ``POST /api/discover/add``       verify, then ingest into the Library (or as a newer version of a policy)
* ``GET  /api/discover/status``    which search providers are configured (never the keys)
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.dependencies import Repository, Settings, get_repository, get_settings
from backend.app.api.errors import ApiError
from backend.app.api.visibility import viewer_contact
from backend.app.discovery.service import DiscoveryError, DiscoveryService

__all__ = ["discover_router"]

discover_router = APIRouter(prefix="/discover", tags=["discovery"])


def _service(repository: Repository, settings: Settings) -> DiscoveryService:
    return DiscoveryService(getattr(repository, "url", None), settings=settings)


def _raise(exc: DiscoveryError):
    raise ApiError(exc.code, exc.message, exc.status) from None


class UrlIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(..., min_length=12, max_length=1000)


class AddIn(UrlIn):
    attach_to_document_id: Optional[str] = Field(None, pattern=r"^DOC-[0-9A-Za-z]{1,20}$")


@discover_router.get("", summary="Search official government sources for policy documents")
def discover(request: Request, q: str = Query(..., min_length=1, max_length=200),
             repository: Repository = Depends(get_repository),
             settings: Settings = Depends(get_settings)) -> Dict[str, Any]:
    try:
        return _service(repository, settings).discover(q, viewer_contact(request))
    except DiscoveryError as exc:
        _raise(exc)


@discover_router.post("/verify", summary="Check one official document: real, readable, and what it says about itself")
def verify(body: UrlIn, request: Request, repository: Repository = Depends(get_repository),
           settings: Settings = Depends(get_settings)) -> Dict[str, Any]:
    try:
        return _service(repository, settings).verify(body.url, viewer_contact(request))
    except DiscoveryError as exc:
        _raise(exc)


@discover_router.post("/add", summary="Verify an official document and add it to your Library")
def add(body: AddIn, request: Request, repository: Repository = Depends(get_repository),
        settings: Settings = Depends(get_settings)) -> Dict[str, Any]:
    try:
        return _service(repository, settings).add(body.url, viewer_contact(request),
                                                  attach_to=body.attach_to_document_id)
    except DiscoveryError as exc:
        _raise(exc)


@discover_router.get("/status", summary="Which search providers are configured")
def status() -> Dict[str, Any]:
    from backend.app.discovery.search import tavily_from_env

    return {"registry": True, "web_search": "tavily" if tavily_from_env() else None,
            "web_search_domains": ["*.gov.in", "*.nic.in", "rbi.org.in", "nabard.org"]}
