"""Connects the Watch agents to the real database, fetcher, pipeline and model."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import text

from backend.app.api.auth import profile_for_contact
from backend.app.api.dependencies import Settings
from backend.app.api.ingestion import IngestionRequest, ingest_pdf_bytes
from backend.app.api.visibility import can_see
from backend.app.comparison.service import ComparisonService
from backend.app.db.engine import connection
from backend.app.db.loader import set_supersedes
from backend.app.db.repository import get_document
from backend.app.watch.agents import WatchError, WatchJob, WatchTools, run_watch
from backend.app.watch.repository import WatchStore
from rag_module.external.fetch import fetch_pdf_bytes
from rag_module.external.registry import is_allowed_url

logger = logging.getLogger("niyamsetu.watch")

__all__ = ["describe_document", "build_tools", "start_run", "is_busy", "start_scheduler"]

_PAGE = 500
_busy: Dict[str, int] = {}
_busy_lock = threading.Lock()


def describe_document(document_id: str, url: Optional[str]) -> Dict[str, Any]:
    """The document with its current version first.

    "Current" is a version no other version supersedes; among those, the
    repository's own order (latest publication date, then latest stored).
    """
    document = get_document(document_id, url=url)
    versions = document["versions"]
    replaced = {v.get("supersedes_version_id") for v in versions if v.get("supersedes_version_id")}
    ordered = sorted(versions, key=lambda v: v["version_id"] in replaced)  # stable sort
    for version in ordered:
        version["checksum"] = (version.get("file_checksum") or "").strip()
    source = ordered[0].get("source_url") if ordered else None
    return {**document, "versions": ordered,
            "source_url": source if source and is_allowed_url(source) else None}


def _model_provider() -> Optional[Any]:
    try:
        from backend.app.db.config import load_dotenv
        from rag_module.config.settings import Settings as RagSettings
        from rag_module.generation.providers import resolve_provider

        from rag_module.generation.providers import with_fallback

        load_dotenv()
        return with_fallback(resolve_provider(RagSettings.from_env()))
    except Exception as exc:  # noqa: BLE001 - the workflow runs without a model
        logger.info("watch: no language model (%s)", type(exc).__name__)
        return None


def build_tools(run_id: int, settings: Settings, url: Optional[str], store: WatchStore,
                provider: Optional[Any]) -> WatchTools:
    def ingest(document_id: str, job: WatchJob, content: bytes) -> Dict[str, Any]:
        with connection(url) as conn:
            row = conn.execute(
                text("SELECT fingerprint, title, department, document_type, reference_no "
                     "FROM documents WHERE public_id = :d"), {"d": document_id}
            ).mappings().first()
        if row is None:
            raise WatchError("that document no longer exists")
        before = describe_document(document_id, url)
        previous = before["versions"][0]["version_id"]
        label = job.version_label or job.publication_date or (
            "received " + datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
        if any(v["version_label"] == label for v in before["versions"]):
            label = f"{label} ({datetime.now(timezone.utc).strftime('%H%M%S')})"
        result = ingest_pdf_bytes(
            IngestionRequest(
                filename=job.filename, content=content, title=row["title"],
                document_group=f"watch:{document_id}", version_label=label,
                issuing_department=row["department"], document_type=row["document_type"],
                publication_date=job.publication_date,
                source_url=before["source_url"] if job.content is None else None,
                retrieved_at=datetime.now(timezone.utc).date().isoformat(),
                # Attached to this document because a person said so (D-9).
                document_fingerprint=row["fingerprint"].strip(),
            ),
            processed_dir=settings.processed_dir, raw_dir=settings.raw_dir, url=url,
            max_file_size_bytes=settings.max_upload_bytes,
        )
        outcome = result.outcome
        if outcome.status == "loaded":
            set_supersedes(outcome.version_public_id, previous, url=url)
        return {"status": outcome.status, "version_id": outcome.version_public_id,
                "document_id": outcome.document_public_id, "page_count": result.page_count}

    def compare(old_id: str, new_id: str) -> Dict[str, Any]:
        service = ComparisonService(url)
        items: List[Dict[str, Any]] = []
        offset = 0
        while True:
            page = service.compare(
                old_id, new_id, change_types=["added", "removed", "modified", "unchanged"],
                include_explanation=False, limit=_PAGE, offset=offset)
            items.extend(page["items"])
            offset += len(page["items"])
            if not page["items"] or offset >= page["total"]:
                return {"items": items, "summary": page["summary"]}

    def impacts(old_id: str, new_id: str) -> List[Any]:
        from backend.app.impact.service import ImpactService

        found, _ = ImpactService(url, ComparisonService(url), provider=provider).pair_impacts(old_id, new_id)
        return found

    def assess(contact: str, old_id: str, new_id: str) -> List[Any]:
        from backend.app.api.visibility import hidden_document_ids
        from backend.app.impact.assessor import Person
        from backend.app.impact.service import ImpactService
        from backend.app.persona.repository import FactStore

        person = Person(profile_for_contact(contact, url), FactStore(url).confirmed(contact))
        return ImpactService(url, ComparisonService(url)).assess_pair(
            contact, person, old_id, new_id, hidden=hidden_document_ids(contact, url))[1]

    def owners(document_id: str) -> List[str]:
        with connection(url) as conn:
            rows = conn.execute(text("SELECT DISTINCT LOWER(user_contact) FROM user_documents "
                                     "WHERE document_public_id = :d"), {"d": document_id}).scalars().all()
        return [c for c in rows if can_see(document_id, c, url)]

    def followers(document_id: str) -> List[str]:
        # Following never grants access: someone who cannot see it hears nothing.
        return [c for c in store.followers(document_id) if can_see(document_id, c, url)]

    return WatchTools(
        describe=lambda d: describe_document(d, url),
        fetch=fetch_pdf_bytes,
        ingest=ingest,
        compare=compare,
        followers=followers,
        profile_of=lambda c: profile_for_contact(c, url),
        alert=store.add_alert,
        record=lambda steps, status, result: store.record_run(run_id, steps, status, result),
        provider=provider,
        impacts=impacts,
        assess=assess,
        owners=owners,
    )


def is_busy(document_id: str) -> bool:
    with _busy_lock:
        return document_id in _busy


def start_run(job: WatchJob, settings: Settings, url: Optional[str], *, background: bool = True) -> int:
    """Create a run and execute it. One run per document at a time."""
    store = WatchStore(url)
    with _busy_lock:
        if job.document_id in _busy:
            return _busy[job.document_id]
        run_id = store.create_run(job.contact, job.document_id, job.trigger)
        _busy[job.document_id] = run_id

    def execute() -> None:
        try:
            run_watch(job, build_tools(run_id, settings, url, store,
                                       _model_provider() if job.explain else None))
            store.touch(job.document_id)
        except Exception:  # noqa: BLE001 - run_watch reports its own failures
            logger.exception("watch run %s crashed", run_id)
            store.record_run(run_id, [], "failed", {"error": "an internal error occurred"})
        finally:
            with _busy_lock:
                _busy.pop(job.document_id, None)

    if background:
        threading.Thread(target=execute, name=f"watch-run-{run_id}", daemon=True).start()
    else:
        execute()
    return run_id


def start_scheduler(settings: Settings, url: Optional[str], hours: float) -> threading.Thread:
    """Check every followed official source every ``hours`` hours."""

    def loop() -> None:
        while True:
            time.sleep(max(hours, 0.05) * 3600)
            try:
                for row in WatchStore(url).all_followed():
                    document_id = row["document_public_id"]
                    if describe_document(document_id, url)["source_url"]:
                        start_run(WatchJob(contact=row["user_contact"], document_id=document_id,
                                           trigger="scheduled"), settings, url, background=False)
            except Exception:  # noqa: BLE001 - try again next round
                logger.exception("scheduled policy watch failed")

    thread = threading.Thread(target=loop, name="watch-scheduler", daemon=True)
    thread.start()
    return thread
