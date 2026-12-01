"""The Policy Watch agents and the coordinator that runs them.

Each agent does one job, reads what the ones before it produced, and records
what it did as a trace step. A step is written as it happens, so the trace on
screen is the run itself and not a replay.

Everything that reaches outside this module (fetching, ingesting, comparing,
storing, the model) is handed in through ``WatchTools``, so the workflow can be
tested without a network, a database or a model.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from backend.app.comparison.change_table import build_change_table, explain_changes

logger = logging.getLogger("niyamsetu.watch")

__all__ = ["WatchTools", "WatchJob", "run_watch", "AGENTS"]

AGENTS = ("Watcher", "Reader", "Comparator", "Verifier", "Impact extractor", "Explainer", "Matcher", "Notifier")


@dataclass
class WatchTools:
    #: document id -> {"title", "versions": [newest first], "source_url"}
    describe: Callable[[str], Dict[str, Any]]
    #: https url -> bytes (allowlisted hosts only)
    fetch: Callable[[str], bytes]
    #: (document id, job, bytes) -> {"status", "version_id", "document_id", "page_count"}
    ingest: Callable[[str, "WatchJob", bytes], Dict[str, Any]]
    #: (old version, new version) -> {"items": [...], "base": {...}, "target": {...}, "summary": {...}}
    compare: Callable[[str, str], Dict[str, Any]]
    followers: Callable[[str], List[str]]
    profile_of: Callable[[str], Dict[str, str]]
    #: (contact, document id, old, new, headline, body) -> True if newly created
    alert: Callable[[str, str, str, str, str, Dict[str, Any]], bool]
    #: Writes the trace and, at the end, the outcome.
    record: Callable[[List[Dict[str, Any]], str, Dict[str, Any]], None]
    #: None when no model is configured: the Explainer then stands down.
    provider: Optional[Any] = None
    #: (old, new) -> the pair's ChangeImpact list (backend/app/impact). None: impact steps stand down.
    impacts: Optional[Callable[[str, str], List[Any]]] = None
    #: (contact, old, new) -> that account's ImpactAssessment list, stored.
    assess: Optional[Callable[[str, str, str], List[Any]]] = None
    #: document id -> accounts that can see it and own it (beyond followers).
    owners: Optional[Callable[[str], List[str]]] = None


@dataclass
class WatchJob:
    contact: str
    document_id: str
    trigger: str  # upload | source_check | scheduled
    content: Optional[bytes] = None
    filename: str = "new-issue.pdf"
    version_label: Optional[str] = None
    publication_date: Optional[str] = None
    explain: bool = True


class _Trace:
    def __init__(self, tools: WatchTools) -> None:
        self.tools = tools
        self.steps: List[Dict[str, Any]] = []
        self._started = 0.0

    def start(self, agent: str, doing: str) -> None:
        self._started = time.perf_counter()
        self.steps.append({"agent": agent, "status": "running", "detail": doing, "ms": None})
        self.tools.record(self.steps, "running", {})

    def finish(self, detail: str, *, status: str = "done", **data: Any) -> None:
        step = self.steps[-1]
        step.update(status=status, detail=detail,
                    ms=round((time.perf_counter() - self._started) * 1000.0))
        if data:
            step["data"] = data
        self.tools.record(self.steps, "running", {})

    def end(self, status: str, result: Dict[str, Any]) -> Dict[str, Any]:
        self.tools.record(self.steps, status, result)
        return {"status": status, "steps": self.steps, "result": result}


def run_watch(job: WatchJob, tools: WatchTools) -> Dict[str, Any]:
    """Run the workflow for one document. Never raises: failure is a result."""
    trace = _Trace(tools)
    try:
        return _run(job, tools, trace)
    except Exception as exc:  # noqa: BLE001 - a failed run is shown, not lost
        logger.exception("policy watch run failed")
        message = str(exc) if type(exc).__name__ in _SAFE_ERRORS else "an internal error occurred"
        if trace.steps:
            trace.finish(f"Stopped: {message}", status="failed")
        return trace.end("failed", {"error": message})


#: Exception types whose messages were written to be shown to a user.
_SAFE_ERRORS = {"ExternalFetchError", "NotAPdfError", "FileTooLargeError", "EmptyFileError",
                "CorruptPdfError", "EncryptedPdfError", "WatchError", "InvalidComparison"}


class WatchError(RuntimeError):
    pass


def _run(job: WatchJob, tools: WatchTools, trace: _Trace) -> Dict[str, Any]:
    # 1. Watcher: is there anything new?
    trace.start("Watcher", "Looking for a new issue")
    document = tools.describe(job.document_id)
    versions = document.get("versions") or []
    if not versions:
        raise WatchError("this document has no stored version to compare with")
    current = versions[0]
    content = job.content
    if content is None:
        url = document.get("source_url")
        if not url:
            raise WatchError("this document has no official source address; upload the new issue instead")
        content = tools.fetch(url)
    checksum = hashlib.sha256(content).hexdigest()
    known = {v.get("checksum"): v.get("version_id") for v in versions}
    if checksum in known:
        trace.finish(f"No change: the file is identical to stored version {known[checksum]}.",
                     checksum=checksum[:12])
        return trace.end("no_change", {"reason": "identical file"})
    arrived = "uploaded" if job.content is not None else "published at the official address"
    trace.finish(f"A different file was {arrived} (fingerprint {checksum[:12]}).", checksum=checksum[:12])

    # 2. Reader: extract it and store it as the next version of this document.
    trace.start("Reader", "Extracting the text page by page")
    stored = tools.ingest(job.document_id, job, content)
    if stored["document_id"] != job.document_id:
        raise WatchError("this file is already stored as a different document, so it was not attached here")
    if stored["status"] == "skipped_duplicate":
        trace.finish("This file is already stored.")
        return trace.end("no_change", {"reason": "already stored"})
    old_id, new_id = current["version_id"], stored["version_id"]
    trace.finish(f"Stored {stored.get('page_count', '?')} pages as {new_id}, after {old_id}.",
                 version_id=new_id)

    # 3. Comparator: align clauses.
    trace.start("Comparator", "Matching clauses between the two issues")
    comparison = tools.compare(old_id, new_id)
    counts = comparison["summary"].get("counts", {})
    trace.finish(
        "Compared {0} and {1}: {2} unchanged, {3} reworded, {4} new, {5} removed.".format(
            old_id, new_id, counts.get("unchanged", 0), counts.get("modified", 0),
            counts.get("added", 0), counts.get("removed", 0)),
        counts=counts)

    # 4. Verifier: every row must be traceable to both texts.
    trace.start("Verifier", "Checking each change against the page it came from")
    table = build_change_table(
        comparison["items"],
        base_version_id=old_id, compare_version_id=new_id,
        base_document_id=job.document_id, compare_document_id=job.document_id,
    )
    noise = table["hidden"]
    trace.finish(
        f"{len(table['rows'])} changes verified, {len(table['rejected'])} rejected. Set aside: "
        f"{noise['spacing_only']} spacing-only, {noise['headings']} headings, "
        f"{noise['moved']} moved elsewhere, {noise['unreadable']} unreadable.",
        verified=len(table["rows"]), rejected=table["rejected"][:10])
    if not table["rows"]:
        return trace.end("no_change", {"reason": "no substantive change", "old_version_id": old_id,
                                       "new_version_id": new_id})
    if all(r.get("tier") == "minor" for r in table["rows"]):
        # Spelling, capitalisation, web addresses: stored and comparable, but nobody is alerted.
        return trace.end("no_change", {"reason": "only wording or formatting changed",
                                       "old_version_id": old_id, "new_version_id": new_id})

    # 5. Impact extractor: who each verified change concerns, and how (rules first).
    trace.start("Impact extractor", "Working out whom each change concerns")
    impacts: List[Any] = []
    if tools.impacts is None:
        trace.finish("Skipped: impact analysis is not configured.", status="skipped")
    else:
        try:
            impacts = tools.impacts(old_id, new_id)
            named = sorted({g.label for i in impacts for g in i.affected_groups if g.role == "direct"})
            trace.finish(f"{len(impacts)} changes analysed. Groups named: {', '.join(named[:5]) or 'none'}.",
                         impacts=len(impacts))
        except Exception as exc:  # noqa: BLE001 - alerts still go out without it
            logger.warning("impact extraction failed (%s)", type(exc).__name__)
            trace.finish("Impact analysis failed; alerts will not say what the changes mean for each person.",
                         status="failed")
            impacts = []

    # 6. Explainer: the only model-written step, checked before it is used.
    summary: Dict[str, Any] = {"text": "", "status": "unavailable", "attempts": 0}
    trace.start("Explainer", "Writing a plain-language summary")
    if tools.provider is None or not job.explain:
        trace.finish("Skipped: no language model is in use. The table stands on its own.", status="skipped")
    else:
        summary = explain_changes(table["rows"], tools.provider)
        if summary["status"] == "verified":
            note = "Summary written; every figure in it was found in the verified table."
            if summary["rejected_figures"]:
                note = (f"First draft rejected for figures not in the table "
                        f"({', '.join(summary['rejected_figures'])}); the rewrite passed.")
            trace.finish(note, attempts=summary["attempts"])
        elif summary["status"] == "trimmed":
            trace.finish("Sentences with unsupported figures were removed from the summary "
                         f"({', '.join(summary['rejected_figures'])}).", attempts=summary["attempts"])
        else:
            trace.finish("The model was unavailable. The table stands on its own.", status="skipped")

    # 7. Matcher: everyone who can see this policy, reassessed against their own profile.
    trace.start("Matcher", "Checking what the changes mean for each person following or holding it")
    followers = list(tools.followers(job.document_id))
    owners = [c for c in (tools.owners(job.document_id) if tools.owners else []) if c not in followers]
    audience = []
    for contact in followers + owners:
        relevant: List[Dict[str, Any]] = []
        counts: Dict[str, int] = {}
        if impacts and tools.assess is not None:
            try:
                for a in tools.assess(contact, old_id, new_id):
                    counts[a.verdict] = counts.get(a.verdict, 0) + 1
                    impact = next((i for i in impacts if i.row_id == a.row_id), None)
                    if a.verdict in ("DIRECT_IMPACT", "POSSIBLE_IMPACT") and impact is not None \
                            and impact.tier in ("important", "needs_review"):
                        relevant.append({"row_id": a.row_id, "verdict": a.verdict, "headline": impact.headline,
                                         "reason": a.reason})
            except Exception as exc:  # noqa: BLE001
                logger.warning("impact assessment failed (%s)", type(exc).__name__)
        else:
            # Without the impact engine: the change table's text-and-profile relevance.
            personal = build_change_table(
                comparison["items"], base_version_id=old_id, compare_version_id=new_id,
                base_document_id=job.document_id, compare_document_id=job.document_id,
                profile=tools.profile_of(contact))
            relevant = [{"row_id": r["row_id"], "verdict": "POSSIBLE_IMPACT", "headline": r.get("headline"),
                         "reason": r["relevance"]["reason"]}
                        for r in personal["rows"] if r["relevance"]["level"] in ("direct", "possible")]
        audience.append((contact, contact in followers, relevant, counts))
    notify = [a for a in audience if a[1] or a[2]]
    trace.finish(f"{len(followers)} follower(s), {len(owners)} other holder(s). "
                 f"{sum(1 for a in audience if a[2])} have changes that may concern them; "
                 f"{len(notify)} will be told.", followers=len(followers), owners=len(owners))

    # 8. Notifier: in-app alerts only. A holder who does not follow the policy
    # is told only when a change has an evidence-backed relationship to them.
    trace.start("Notifier", "Creating in-app alerts")
    title = document.get("title") or job.document_id
    created = 0
    for contact, follows, relevant, counts in notify:
        direct = sum(1 for r in relevant if r["verdict"] == "DIRECT_IMPACT")
        why = (f"{len(relevant)} change{'s' if len(relevant) != 1 else ''} may concern you"
               + (f" ({direct} directly)" if direct else "") if relevant
               else "none shown to concern your profile")
        headline = f"{title}: {table['headline']} {why[0].upper() + why[1:]}."
        body = {"summary": summary["text"], "summary_status": summary["status"],
                "rows": table["rows"][:25], "total_rows": len(table["rows"]),
                "mentions_you": len(relevant), "impact": {"relevant": relevant[:10], "counts": counts},
                "surfaced_because": "you follow this policy" if follows else
                "a change may concern your profile, and this policy is in your documents"}
        created += bool(tools.alert(contact, job.document_id, old_id, new_id, headline, body))
    trace.finish(f"{created} alert(s) created. Nothing is sent outside the app.", alerts=created)

    return trace.end("changed", {
        "old_version_id": old_id, "new_version_id": new_id, "headline": table["headline"],
        "counts": table["counts"], "summary": summary["text"], "alerts": created,
    })
