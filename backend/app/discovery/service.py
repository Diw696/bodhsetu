"""Discovery workflow: search, filter, verify, add. Each call records one Supervisor run.

Status lifecycle (``discovered_documents.status``):

    DISCOVERED            found by a search on an official host; nothing fetched yet
    PENDING_VERIFICATION  fetch attempted but not conclusive (site unreachable, or a web
                          page rather than a PDF) -- needs another try or a person
    VERIFIED              fetched over https from an official host, a real PDF with text;
                          title / date / reference / issuer read from the document
    PROCESSED             in BodhSetu's store (ingested now, or the same file already was)
    SUPERSEDED            reserved: set only from official evidence, never inferred
    REJECTED              not an official host, not a document, scanned without text,
                          too large -- with the reason

Nothing is "the latest version" because a search ranked it first.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from sqlalchemy import text

from backend.app.discovery import search as search_mod
from backend.app.discovery.metadata import read_pdf_facts
from backend.app.discovery.official import FetchRefused, domain_authority, is_official_url, safe_fetch
from backend.app.supervisor.audit import RunRecord, StepRecord, account_ref, new_request_id, record_event, record_run

logger = logging.getLogger("niyamsetu.discovery")

__all__ = ["DiscoveryError", "DiscoveryService"]

_FETCHED: Dict[str, Tuple[float, str, bytes, str]] = {}
_FETCH_LOCK = threading.Lock()
_FETCH_TTL = 600


class DiscoveryError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _ms(since: float) -> float:
    return round((time.perf_counter() - since) * 1000, 1)


def _row_view(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: row.get(k) for k in ("url", "host", "title", "snippet", "authority", "authority_basis",
                                   "reference_no", "content_type", "found_via", "status", "status_reason",
                                   "page_count", "document_id", "version_id", "date_basis")}
    pd = row.get("publication_date")
    out["publication_date"] = pd.isoformat() if hasattr(pd, "isoformat") else pd
    ca = row.get("checked_at")
    out["checked_at"] = ca.isoformat() if hasattr(ca, "isoformat") else ca
    return out


class DiscoveryService:
    def __init__(self, url: Optional[str], *, tavily: Any = "env", fetch: Callable = safe_fetch,
                 settings: Any = None) -> None:
        self.url = url
        self.tavily = search_mod.tavily_from_env() if tavily == "env" else tavily
        self.fetch = fetch
        self.settings = settings

    # ------------------------------------------------------------ storage

    def _get(self, conn, url: str) -> Optional[Dict[str, Any]]:
        row = conn.execute(text("SELECT * FROM discovered_documents WHERE url = :u"), {"u": url}).mappings().first()
        return dict(row) if row else None

    def _upsert_found(self, hit: search_mod.SearchHit, status: str, reason: Optional[str]) -> Dict[str, Any]:
        from backend.app.db.engine import transaction

        host = (urlparse(hit.url).hostname or "").lower()
        reg = hit.registry or {}
        authority = str(reg["publisher"]) if reg.get("publisher") else domain_authority(host)
        basis = "registry" if reg.get("publisher") else ("domain" if authority else None)
        ctype = "pdf" if urlparse(hit.url).path.lower().endswith(".pdf") else "unknown"
        with transaction(self.url) as conn:
            conn.execute(text(
                "INSERT INTO discovered_documents (url, host, title, snippet, authority, authority_basis, "
                "content_type, found_via, status, status_reason) VALUES (:url, :host, :title, :snippet, :auth, "
                ":basis, :ctype, :via, :status, :reason) ON CONFLICT (url) DO UPDATE SET "
                "title = COALESCE(discovered_documents.title, EXCLUDED.title), "
                "snippet = COALESCE(EXCLUDED.snippet, discovered_documents.snippet)"),
                {"url": hit.url, "host": host, "title": hit.title[:300] or None, "snippet": hit.snippet or None,
                 "auth": authority, "basis": basis, "ctype": ctype, "via": hit.found_via, "status": status,
                 "reason": reason})
            return self._get(conn, hit.url)

    def _update(self, url: str, **fields: Any) -> Dict[str, Any]:
        from backend.app.db.engine import transaction

        sets = ", ".join(f"{k} = :{k}" for k in fields)
        with transaction(self.url) as conn:
            conn.execute(text(f"UPDATE discovered_documents SET {sets}, checked_at = now() WHERE url = :url"),
                         {**fields, "url": url})
            return self._get(conn, url)

    def _library_matches(self, urls: List[str], contact: str) -> Dict[str, Dict[str, str]]:
        """Stored versions whose recorded source is one of these URLs, visible to this account."""
        if not urls:
            return {}
        from backend.app.api.visibility import hidden_document_ids
        from backend.app.db.engine import connection

        hidden = hidden_document_ids(contact, self.url) if contact else set()
        with connection(self.url) as conn:
            rows = conn.execute(text(
                "SELECT v.source_url, d.public_id AS document_id, v.public_id AS version_id FROM document_versions v "
                "JOIN documents d ON d.id = v.document_id WHERE v.source_url = ANY(:u)"), {"u": urls}).mappings().all()
        return {r["source_url"]: dict(r) for r in rows if r["document_id"] not in hidden}

    # ------------------------------------------------------------- search

    def discover(self, query: str, contact: str) -> Dict[str, Any]:
        query = re.sub(r"\s+", " ", (query or "")).strip()
        if len(query) < 3:
            raise DiscoveryError("VALIDATION_ERROR", "Type at least three letters to search.")
        if len(query) > 200:
            raise DiscoveryError("VALIDATION_ERROR", "Please shorten the search to 200 characters.")
        run = RunRecord(request_id=new_request_id(), account_ref=account_ref(contact), operation="discovery",
                        intents=["discover"])
        started = time.perf_counter()
        providers: Dict[str, str] = {}

        t = time.perf_counter()
        hits = search_mod.search_registry(query)
        providers["registry"] = "ok"
        run.steps.append(StepRecord(name="search_registry", agent="Discovery", status="done", ms=_ms(t),
                                    output_schema="SearchHit[]"))

        web: List[search_mod.SearchHit] = []
        if self.tavily is None:
            providers["tavily"] = "not_configured"
            run.steps.append(StepRecord(name="search_web", agent="Discovery", status="skipped", tool="tavily"))
        else:
            t = time.perf_counter()
            cached = search_mod.cached(query)
            try:
                if cached is None:
                    search_mod.rate_limit(account_ref(contact) or "anonymous")
                    web = self.tavily.search(query)
                    search_mod.store(query, web)
                    providers["tavily"] = "ok"
                else:
                    web, providers["tavily"] = cached, "cached"
                run.steps.append(StepRecord(name="search_web", agent="Discovery", status="done", ms=_ms(t),
                                            tool="tavily", output_schema="SearchHit[]"))
            except search_mod.RateLimited as exc:
                raise DiscoveryError("RATE_LIMITED", str(exc), 429) from None
            except Exception as exc:  # noqa: BLE001 - the registry still answers
                providers["tavily"] = f"unavailable: {exc}"
                run.status = "degraded"
                run.failure = "web search unavailable"
                run.steps.append(StepRecord(name="search_web", agent="Discovery", status="failed", ms=_ms(t),
                                            tool="tavily"))

        t = time.perf_counter()
        official, rejected = search_mod.official_only(web)
        seen, merged = set(), []
        for hit in hits + official:
            key = hit.url.split("#")[0]
            if key not in seen:
                seen.add(key)
                merged.append(hit)
        run.steps.append(StepRecord(name="filter_official", agent="Source verification", status="done", ms=_ms(t)))

        t = time.perf_counter()
        rows = []
        for hit in merged[:12]:
            row = self._upsert_found(hit, "DISCOVERED", None)
            view = _row_view(row)
            view["published_hint"] = hit.published_hint
            rows.append(view)
        library = self._library_matches([r["url"] for r in rows], contact)
        # A file verified as identical to a stored one carries that document's id,
        # even when the stored copy came from elsewhere (an upload, another URL).
        hidden = set()
        if contact and any(r.get("document_id") for r in rows):
            from backend.app.api.visibility import hidden_document_ids

            hidden = hidden_document_ids(contact, self.url)
        for r in rows:
            match = library.get(r["url"])
            if not match and contact and r.get("document_id") and r["document_id"] not in hidden:
                match = {"document_id": r["document_id"]}
            r["in_library"] = bool(match)
            if match:
                r["library_document_id"] = match["document_id"]
        run.steps.append(StepRecord(name="duplicate_check", agent="Source verification", status="done", ms=_ms(t)))
        run.duration_ms = _ms(started)
        run.verification = {"results": len(rows), "rejected_non_official": rejected}
        record_run(run, self.url)
        record_event("document_discovered", contact, self.url, request_id=run.request_id, count=len(rows),
                     rejected=rejected)
        return {"query": query, "results": rows, "rejected_non_official": rejected, "providers": providers,
                "request_id": run.request_id,
                "note": ("Only official government sites are shown. Being found does not make a document "
                         "verified: BodhSetu checks the file itself before it can be added.")}

    # ------------------------------------------------------------- verify

    def _fetch(self, url: str) -> Tuple[str, bytes, str]:
        with _FETCH_LOCK:
            hit = _FETCHED.get(url)
            if hit and time.time() - hit[0] < _FETCH_TTL:
                return hit[1], hit[2], hit[3]
        final, body, ctype = self.fetch(url)
        with _FETCH_LOCK:
            _FETCHED[url] = (time.time(), final, body, ctype)
            for k in sorted(_FETCHED, key=lambda k: _FETCHED[k][0])[:-8]:
                _FETCHED.pop(k, None)
        return final, body, ctype

    def verify(self, url: str, contact: str, *, run: Optional[RunRecord] = None) -> Dict[str, Any]:
        url = (url or "").strip()
        if not is_official_url(url):
            raise DiscoveryError("NOT_OFFICIAL", "Only https links on official government sites can be checked.")
        own_run = run is None
        run = run or RunRecord(request_id=new_request_id(), account_ref=account_ref(contact),
                               operation="discovery", intents=["verify"])
        started = time.perf_counter()
        from backend.app.db.engine import connection

        with connection(self.url) as conn:
            existing = self._get(conn, url)
        if existing is None:
            existing = self._upsert_found(search_mod.SearchHit(url=url, title="", found_via="pasted"), "DISCOVERED", None)

        t = time.perf_counter()
        try:
            final, body, ctype = self._fetch(url)
        except FetchRefused as exc:
            run.steps.append(StepRecord(name="fetch", agent="Document extraction", status="failed", ms=_ms(t)))
            row = self._update(url, status="PENDING_VERIFICATION", status_reason=f"Could not check yet: {exc}.")
            return self._finish(run, own_run, started, contact, row, failure="fetch failed")
        run.steps.append(StepRecord(name="fetch", agent="Document extraction", status="done", ms=_ms(t)))

        if not body.startswith(b"%PDF"):
            attachments = self._attachments(final, body, ctype) if "html" in ctype or body[:200].lstrip().startswith(b"<") else []
            reason = ("This is a web page, not a PDF. Only PDF documents can be added to the Library"
                      + (f"; it links to {len(attachments)} official PDF(s) shown below." if attachments else "."))
            row = self._update(url, status="PENDING_VERIFICATION", status_reason=reason, content_type="html")
            out = self._finish(run, own_run, started, contact, row)
            out["attachments"] = attachments
            return out

        t = time.perf_counter()
        checksum = hashlib.sha256(body).hexdigest()
        try:
            facts = read_pdf_facts(body)
        except Exception as exc:  # noqa: BLE001 - a malformed PDF is a rejected source
            run.steps.append(StepRecord(name="read_metadata", agent="Source verification", status="failed", ms=_ms(t)))
            row = self._update(url, status="REJECTED", status_reason=f"The PDF could not be read ({type(exc).__name__}).",
                               content_type="pdf", checksum=checksum)
            return self._finish(run, own_run, started, contact, row, failure="unreadable pdf")
        run.steps.append(StepRecord(name="read_metadata", agent="Source verification", status="done", ms=_ms(t),
                                    output_schema="DocumentFacts"))
        if facts.text_chars < 40:
            row = self._update(url, status="REJECTED", content_type="pdf", checksum=checksum, page_count=facts.page_count,
                               status_reason="The PDF has no readable text (probably scanned), so its contents cannot be checked.")
            return self._finish(run, own_run, started, contact, row)

        t = time.perf_counter()
        with connection(self.url) as conn:
            dup = conn.execute(text(
                "SELECT d.public_id AS document_id, v.public_id AS version_id FROM document_versions v "
                "JOIN documents d ON d.id = v.document_id WHERE v.file_checksum = :c"), {"c": checksum}).mappings().first()
        run.steps.append(StepRecord(name="duplicate_check", agent="Source verification", status="done", ms=_ms(t)))

        host = (urlparse(final).hostname or "").lower()
        authority, a_basis = existing.get("authority"), existing.get("authority_basis")
        if a_basis != "registry" and facts.authority:
            authority, a_basis = facts.authority, "document_text"
        if not authority:
            authority, a_basis = domain_authority(host), ("domain" if domain_authority(host) else None)
        fields = dict(content_type="pdf", checksum=checksum, page_count=facts.page_count,
                      title=existing.get("title") or facts.title or urlparse(final).path.rsplit("/", 1)[-1],
                      authority=authority, authority_basis=a_basis,
                      publication_date=facts.publication_date,
                      date_basis=facts.basis.get("publication_date"), reference_no=facts.reference_no)
        if dup:
            row = self._update(url, status="PROCESSED", document_id=dup["document_id"], version_id=dup["version_id"],
                               status_reason="This exact file is already stored in BodhSetu.", **fields)
        else:
            row = self._update(url, status="VERIFIED", status_reason=(
                f"Official site ({host}), real PDF with readable text, {facts.page_count} pages. "
                + ("Date and reference read from the document." if facts.publication_date or facts.reference_no
                   else "The document does not state a date in a form we could read.")), **fields)
        record_event("document_verified", contact, self.url, request_id=run.request_id, host=host,
                     status=row["status"], checksum=checksum[:12], pages=facts.page_count)
        out = self._finish(run, own_run, started, contact, row)
        out["document_type"] = facts.document_type
        return out

    def _attachments(self, base: str, body: bytes, ctype: str) -> List[Dict[str, Any]]:
        html = body[:2_000_000].decode("utf-8", "replace")
        links = []
        for href, label in re.findall(r'<a\b[^>]*href=["\']([^"\']+\.pdf)["\'][^>]*>(.*?)</a>', html, re.I | re.S):
            full = urljoin(base, href.strip())
            if is_official_url(full) and full not in [l["url"] for l in links]:
                name = re.sub(r"<[^>]+>|\s+", " ", label).strip()[:200] or full.rsplit("/", 1)[-1]
                links.append({"url": full, "title": name})
            if len(links) >= 6:
                break
        out = []
        for link in links:
            row = self._upsert_found(search_mod.SearchHit(url=link["url"], title=link["title"], found_via="attachment"),
                                     "DISCOVERED", None)
            out.append(_row_view(row))
        return out

    def _finish(self, run: RunRecord, own_run: bool, started: float, contact: str, row: Dict[str, Any],
                failure: Optional[str] = None) -> Dict[str, Any]:
        if failure:
            run.status, run.failure = "degraded", failure
        if own_run:
            run.duration_ms = _ms(started)
            run.verification = {"status": row.get("status")}
            record_run(run, self.url)
        out = _row_view(row)
        out["request_id"] = run.request_id
        return out

    # ---------------------------------------------------------------- add

    def add(self, url: str, contact: str, *, attach_to: Optional[str] = None) -> Dict[str, Any]:
        if not contact:
            raise DiscoveryError("AUTH_REQUIRED", "Sign in to add documents to your Library.", 401)
        run = RunRecord(request_id=new_request_id(), account_ref=account_ref(contact), operation="discovery",
                        intents=["add"])
        started = time.perf_counter()
        checked = self.verify(url, contact, run=run)
        from backend.app.api.auth import link_document_owner

        if checked["status"] == "PROCESSED" and checked.get("document_id") and not attach_to:
            link_document_owner(contact, checked["document_id"], self.url)
            run.duration_ms = _ms(started)
            record_run(run, self.url)
            return {**checked, "added": "already_stored",
                    "message": "This document was already in BodhSetu; it is now in your Library too."}
        if checked["status"] not in ("VERIFIED", "PROCESSED"):
            run.status, run.failure, run.duration_ms = "failed", "not verified", _ms(started)
            record_run(run, self.url)
            raise DiscoveryError("NOT_VERIFIED", checked.get("status_reason") or "This document could not be verified.")

        t = time.perf_counter()
        _, body, _ = self._fetch(url)
        result = self._ingest(checked, body, contact, attach_to)
        run.steps.append(StepRecord(name="ingest", agent="Ingestion", status="done", ms=_ms(t),
                                    tool="ingest_pdf_bytes"))
        outcome = result.outcome
        if not outcome.document_public_id:
            run.status, run.failure, run.duration_ms = "failed", "ingestion failed", _ms(started)
            record_run(run, self.url)
            raise DiscoveryError("EXTRACTION_FAILED", outcome.message or "The document could not be processed.")
        link_document_owner(contact, outcome.document_public_id, self.url)
        row = self._update(url, status="PROCESSED", document_id=outcome.document_public_id,
                           version_id=outcome.version_public_id,
                           status_reason="Added to BodhSetu from the official site.")
        record_event("document_ingested", contact, self.url, request_id=run.request_id,
                     document_id=outcome.document_public_id, version_id=outcome.version_public_id,
                     found_via=row.get("found_via"), pages=result.page_count)
        run.duration_ms = _ms(started)
        run.verification = {"status": "PROCESSED"}
        record_run(run, self.url)
        return {**_row_view(row), "added": "ingested" if outcome.status == "loaded" else outcome.status,
                "request_id": run.request_id, "message": "Added to your Library."}

    def _ingest(self, checked: Dict[str, Any], body: bytes, contact: str, attach_to: Optional[str]):
        from backend.app.api.ingestion import IngestionRequest, ingest_pdf_bytes

        today = datetime.now(timezone.utc).date().isoformat()
        fingerprint, title, group = None, checked.get("title") or "Official document", None
        if attach_to:
            from backend.app.api.visibility import hidden_document_ids
            from backend.app.db.engine import connection

            if attach_to in hidden_document_ids(contact, self.url):
                raise DiscoveryError("DOCUMENT_NOT_FOUND", "No such document in your Library.", 404)
            with connection(self.url) as conn:
                doc = conn.execute(text("SELECT fingerprint, title FROM documents WHERE public_id = :d"),
                                   {"d": attach_to}).mappings().first()
            if doc is None:
                raise DiscoveryError("DOCUMENT_NOT_FOUND", "No such document in your Library.", 404)
            fingerprint, title, group = doc["fingerprint"].strip(), doc["title"], f"discovered:{attach_to}"
        label = checked.get("publication_date") or f"retrieved {today}"
        return ingest_pdf_bytes(
            IngestionRequest(
                filename=f"discovered-{hashlib.sha256(checked['url'].encode()).hexdigest()[:12]}.pdf",
                content=body, title=title[:300],
                document_group=group or f"discovered-{hashlib.sha256(checked['url'].encode()).hexdigest()[:16]}",
                version_label=str(label)[:60], issuing_department=checked.get("authority"),
                document_type=None, reference_no=checked.get("reference_no"),
                publication_date=checked.get("publication_date"), source_url=checked["url"], retrieved_at=today,
                document_fingerprint=fingerprint),
            processed_dir=self.settings.processed_dir, raw_dir=self.settings.raw_dir, url=self.url,
            max_file_size_bytes=self.settings.max_upload_bytes)
