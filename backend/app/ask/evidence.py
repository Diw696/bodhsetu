"""Evidence provenance and the four citation checks, all deterministic.

For every citation in an answer:

    source_exists      the cited document version is stored (or the external page was read)
    location_verified  the cited page lies inside the clause's stored page range
    quote_verified     the quote is a verbatim (or whitespace-normalised) substring of the clause
                       -- checked upstream by the citation verifier; recorded here
    claim_supported    how much of the sentence carrying the marker is found in the clause
                       text: "supported" / "partial" / "weak" / "not_checked". A word-overlap
                       test, not proof -- it catches a citation attached to the wrong sentence,
                       it cannot certify a paraphrase.

Provenance is read from the stored version (official URL, issuer, publication
date, original file name) so a reader can go back to the original.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy import text

logger = logging.getLogger("niyamsetu.ask.evidence")

__all__ = ["provenance", "claim_sentence", "claim_support", "enrich_citations"]

_STOP = frozenset("""a an the and or of to in on for with by from at as is are was were be been this that these those
it its their they them which who whom whose what when where how than then there here such any all each every not no
nor but if so may shall will can could would should must also under over into upon per via about above below between
your you our we i me my he she his her has have had do does did done being""".split())
_MARKER = r"(?:\[|【|［)\s*{m}\s*(?:\]|】|］)"


def _words(text_: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9₹%]+", (text_ or "").lower()) if len(w) > 2 and w not in _STOP]


def provenance(version_ids: Iterable[str], url: Optional[str]) -> Dict[str, Dict[str, Any]]:
    ids = sorted({v for v in version_ids if v})
    if not ids:
        return {}
    try:
        from backend.app.db.engine import connection

        with connection(url) as conn:
            rows = conn.execute(text(
                "SELECT v.public_id AS version_id, v.source_url, v.publication_date, v.original_filename, "
                "v.version_label, d.department, d.title, d.reference_no FROM document_versions v "
                "JOIN documents d ON d.id = v.document_id WHERE v.public_id = ANY(:ids)"), {"ids": ids}).mappings().all()
    except Exception as exc:  # noqa: BLE001 - provenance is additive; the answer stands without it
        logger.warning("provenance unavailable (%s)", type(exc).__name__)
        return {}
    out = {}
    for r in rows:
        pd = r["publication_date"]
        out[r["version_id"]] = {"source_url": r["source_url"], "publisher": r["department"],
                                "publication_date": pd.isoformat() if pd else None,
                                "original_filename": r["original_filename"], "version_label": r["version_label"],
                                "reference_no": r["reference_no"]}
    return out


def claim_sentence(answer: str, marker: Optional[str]) -> Optional[str]:
    """The sentence(s) of the answer that carry this marker, markers removed."""
    if not marker or not answer:
        return None
    pattern = re.compile(_MARKER.format(m=re.escape(marker)))
    any_marker = re.compile(r"(?:\[|【|［)\s*S?\d+\s*(?:\]|】|］)")
    sentences: List[str] = []
    for part in re.split(r"(?<=[.!?])\s+|\n+", answer):
        # "...processes. [S1][S2]" -- markers after the full stop belong to the sentence before.
        if sentences and part.strip() and not any_marker.sub("", part).strip(" .,;"):
            sentences[-1] = f"{sentences[-1]} {part}"
        else:
            sentences.append(part)
    hits = [s for s in sentences if pattern.search(s)]
    if not hits:
        return None
    return re.sub(r"(?:\[|【|［)\s*S?\d+\s*(?:\]|】|］)", " ", " ".join(hits)).strip()


def claim_support(sentence: Optional[str], clause_text: str) -> str:
    if not sentence:
        return "not_checked"
    claim = set(_words(sentence))
    if len(claim) < 2:
        return "not_checked"
    have = set(_words(clause_text))
    share = len(claim & have) / len(claim)
    return "supported" if share >= 0.5 else ("partial" if share >= 0.25 else "weak")


def enrich_citations(citations: List[Any], answer: str, clause_text: Dict[str, str], url: Optional[str],
                     page_ranges: Dict[str, List[int]]) -> None:
    """Add evidence ids, provenance and the four checks, in place (pydantic models or dicts)."""
    def get(c, k):
        return c.get(k) if isinstance(c, dict) else getattr(c, k, None)

    def put(c, k, v):
        if isinstance(c, dict):
            c[k] = v
        else:
            setattr(c, k, v)

    meta = provenance((get(c, "version_id") for c in citations if get(c, "source_kind") != "external"), url)
    for c in citations:
        external = get(c, "source_kind") == "external"
        info = meta.get(get(c, "version_id")) or {}
        if not external and info:
            for key in ("source_url", "publisher"):
                if not get(c, key) and info.get(key):
                    put(c, key, info[key])
            put(c, "publication_date", info.get("publication_date"))
            put(c, "original_filename", info.get("original_filename"))
        clause = clause_text.get(get(c, "clause_id")) or ""
        page = get(c, "page_number") or get(c, "page_start")
        pages = page_ranges.get(get(c, "clause_id")) or [get(c, "page_start"), get(c, "page_end")]
        status = str(get(c, "verification_status") or "")
        put(c, "evidence_id", f"EV-{get(c, 'clause_id')}")
        put(c, "checks", {
            "source_exists": "yes" if (external and get(c, "source_url")) or info else "unknown",
            "location_verified": "yes" if page is not None and pages[0] is not None
            and pages[0] <= page <= (pages[-1] or pages[0]) else "no",
            "quote_verified": {"STRICT_VERBATIM": "verbatim", "AUDITED_SPAN_MATCH": "normalised"}.get(status, "no"),
            "claim_supported": claim_support(claim_sentence(answer, get(c, "marker")), clause or get(c, "quote") or ""),
        })
