"""Which issue is older? Evidence, not upload order.

Two sources, never guessed between:

* the publication date recorded at upload (metadata a person typed), and
* the revision or issue date printed near the top of each document's first page
  ("Revised as on 21.6.2019", "dated July 01, 2019"), quoted with its page.

The result says which of them supports the order the reader picked, or that
they disagree, or that neither exists -- in which case the comparison simply
follows the order chosen, and says so.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, Mapping, Optional

from sqlalchemy import text

__all__ = ["chronology", "printed_date"]

_MONTHS = {m: i for i, m in enumerate(
    "january february march april may june july august september october november december".split(), start=1)}
_MONTHS.update({m[:3]: i for m, i in list(_MONTHS.items())})

_NUMERIC = r"(\d{1,2})[./-](\d{1,2})[./-]((?:19|20)\d{2})"
_WORDY_DMY = r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+((?:19|20)\d{2})"
_WORDY_MDY = r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+((?:19|20)\d{2})"
_ANY_DATE = f"(?:{_NUMERIC}|{_WORDY_DMY}|{_WORDY_MDY})"
#: A date introduced as the document's own date. The first one found wins.
_CUES = re.compile(
    r"\b(?:revised\s+(?:as\s+)?on|updated\s+(?:as\s+)?on|as\s+on|dated|issued\s+on|"
    r"with\s+effect\s+from|w\.?\s?e\.?\s?f\.?)\s*[:\-]?\s*" + _ANY_DATE,
    re.IGNORECASE,
)
_BARE = re.compile(_ANY_DATE)


def _to_date(groups) -> Optional[date]:
    g = [x for x in groups]
    try:
        if g[0]:
            return date(int(g[2]), int(g[1]), int(g[0]))
        if g[3]:
            month = _MONTHS.get(g[4].lower()[:3] if g[4].lower()[:3] in _MONTHS else g[4].lower())
            return date(int(g[5]), month, int(g[3])) if month else None
        if g[6]:
            month = _MONTHS.get(g[6].lower()[:3])
            return date(int(g[8]), month, int(g[7])) if month else None
    except (TypeError, ValueError):
        return None
    return None


def printed_date(page_text: str) -> Optional[Dict[str, Any]]:
    """The document's own date from the top of its first page, with the quote."""
    head = " ".join((page_text or "").split())[:1500]
    match = _CUES.search(head)
    if match:
        found = _to_date(match.groups())
        if found:
            return {"date": found.isoformat(), "quote": match.group(0), "page": 1, "cue": True}
    match = _BARE.search(head[:500])
    if match:
        found = _to_date(match.groups())
        if found:
            return {"date": found.isoformat(), "quote": match.group(0), "page": 1, "cue": False}
    return None


def _first_page(version_id: str, url: Optional[str]) -> str:
    from backend.app.db.engine import connection

    with connection(url) as conn:
        row = conn.execute(
            text("SELECT COALESCE(p.normalized_text, p.raw_text) FROM pages p "
                 "JOIN document_versions v ON v.id = p.version_id "
                 "WHERE v.public_id = :v ORDER BY p.page_number LIMIT 1"),
            {"v": version_id},
        ).scalar()
    return row or ""


def chronology(base: Mapping[str, Any], target: Mapping[str, Any], url: Optional[str] = None,
               *, page_reader=None) -> Dict[str, Any]:
    """How well the evidence supports reading ``base`` as the older issue."""
    read = page_reader or (lambda version_id: _first_page(version_id, url))
    sides = {}
    for name, version in (("base", base), ("compare", target)):
        try:
            printed = printed_date(read(version["version_id"]))
        except Exception:  # noqa: BLE001 - chronology is advisory
            printed = None
        sides[name] = {"version_id": version["version_id"],
                       "publication_date": version.get("publication_date"),
                       "printed": printed}

    def order(a: Optional[str], b: Optional[str]) -> Optional[int]:
        if not a or not b:
            return None
        return (a > b) - (a < b)

    meta = order(sides["base"]["publication_date"], sides["compare"]["publication_date"])
    printed = order(*(s["printed"]["date"] if s["printed"] else None for s in sides.values()))

    def quote(name: str) -> str:
        p = sides[name]["printed"]
        return f"“{p['quote']}”" if p else ""

    if printed is not None and meta is not None and (printed > 0) != (meta > 0) and printed and meta:
        status = "conflict"
        message = ("The recorded publication dates and the dates printed in the documents disagree about "
                   f"which is newer ({quote('base')} vs {quote('compare')}). Check both before relying on the order.")
    elif printed is not None and printed > 0:
        status = "reversed"
        message = (f"The documents' own dates suggest the order is reversed: the one shown as older says "
                   f"{quote('base')}, the one shown as newer says {quote('compare')}. Swap them to read old → new.")
    elif printed is not None and printed < 0:
        status = "confirmed_by_text"
        message = (f"Order confirmed by the dates printed on page 1 of each: {quote('base')} → {quote('compare')}.")
    elif meta is not None and meta < 0:
        status = "confirmed_by_metadata"
        message = "Order taken from the publication dates recorded when the documents were added."
    elif meta is not None and meta > 0:
        status = "reversed"
        message = "The recorded publication dates suggest the order is reversed."
    else:
        status = "unknown"
        message = ("We couldn't confirm the publication dates. The documents are shown in the order selected.")
    return {"status": status, "message": message, "base": sides["base"], "compare": sides["compare"]}
