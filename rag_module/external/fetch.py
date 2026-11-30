"""Fetching and reading external pages, safely and with a cache.

The rules: https and an allowlisted host only (checked again after redirects),
a hard size cap, a short timeout, and no cookies or credentials. Whatever comes
back is text and nothing else -- never executed, never interpolated into a path.
"""

from __future__ import annotations

import io
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import httpx

from rag_module.external.registry import is_allowed_url

logger = logging.getLogger(__name__)

__all__ = [
    "ExternalFetchError",
    "FetchedDocument",
    "contact",
    "fetch_pdf_bytes",
    "fetch_pdf_pages",
    "get_json",
    "now_iso",
    "user_agent",
]

_BASE_AGENT = "NiyamSetuBot/0.1 (educational policy-search project)"


def contact() -> Optional[str]:
    """A URL or e-mail identifying who is making requests, from the environment.

    Wikimedia's user-agent policy requires one and answers 403 without it.
    It is read from ``NIYAMSETU_EXTERNAL_CONTACT`` and never hard-coded: it is
    the project owner's to choose, and it is sent to outside servers.
    """
    value = os.environ.get("NIYAMSETU_EXTERNAL_CONTACT", "").strip()
    return value or None


def user_agent() -> str:
    who = contact()
    return f"{_BASE_AGENT}; {who}" if who else _BASE_AGENT


MAX_BYTES = 12 * 1024 * 1024
TIMEOUT_SECONDS = 25.0
CACHE_TTL_SECONDS = 6 * 3600
MAX_PDF_PAGES = 200


class ExternalFetchError(RuntimeError):
    """A source could not be read. The message is safe to show the user."""


@dataclass
class FetchedDocument:
    url: str
    pages: List[str]  # whitespace-collapsed text; page number = index + 1
    fetched_at: str   # ISO-8601 UTC; shown to the reader as the access date


_cache: Dict[str, Tuple[float, FetchedDocument]] = {}
_lock = threading.Lock()


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _get(url: str, *, accept: Optional[str] = None) -> httpx.Response:
    if not is_allowed_url(url):
        raise ExternalFetchError("that address is not on the list of permitted sources")
    headers = {"User-Agent": user_agent()}
    if accept:
        headers["Accept"] = accept
    try:
        response = httpx.get(
            url, headers=headers, timeout=TIMEOUT_SECONDS, follow_redirects=True
        )
    except httpx.HTTPError as exc:
        raise ExternalFetchError(f"could not reach the source ({type(exc).__name__})") from exc
    if not is_allowed_url(str(response.url)):
        raise ExternalFetchError("the source redirected outside the permitted list")
    if response.status_code != 200:
        raise ExternalFetchError(f"the source answered HTTP {response.status_code}")
    if len(response.content) > MAX_BYTES:
        raise ExternalFetchError("the document is larger than the size limit")
    return response


def get_json(url: str):
    """GET a JSON document from an allowlisted host."""
    response = _get(url, accept="application/json")
    try:
        return response.json()
    except ValueError as exc:
        raise ExternalFetchError("the source did not return valid JSON") from exc


def fetch_pdf_bytes(url: str) -> bytes:
    """The raw bytes of an allowlisted PDF, checked to really be a PDF."""
    response = _get(url, accept="application/pdf")
    if not response.content.startswith(b"%PDF"):
        raise ExternalFetchError("the address did not return a PDF")
    return response.content


def fetch_pdf_pages(url: str) -> FetchedDocument:
    """Download a PDF and return its text page by page (cached for a few hours)."""
    with _lock:
        hit = _cache.get(url)
        if hit and time.time() - hit[0] < CACHE_TTL_SECONDS:
            return hit[1]

    content = fetch_pdf_bytes(url)

    from pypdf import PdfReader  # already a pinned project dependency

    try:
        reader = PdfReader(io.BytesIO(content))
        pages = []
        for page in list(reader.pages)[:MAX_PDF_PAGES]:
            text = page.extract_text() or ""
            pages.append(re.sub(r"\s+", " ", text).strip())
    except Exception as exc:  # noqa: BLE001 - a malformed PDF is a failed source
        raise ExternalFetchError(f"the PDF could not be read ({type(exc).__name__})") from exc
    if not any(pages):
        raise ExternalFetchError("the PDF contains no extractable text")

    document = FetchedDocument(url=url, pages=pages, fetched_at=now_iso())
    with _lock:
        _cache[url] = (time.time(), document)
    logger.info("external: fetched %s (%d pages)", url, len(pages))
    return document
