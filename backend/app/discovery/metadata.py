"""Metadata read from a document's own first pages -- never guessed.

Each field is returned with where it came from. A field the text does not
support is ``None``: a missing publication date is shown as "not stated",
never filled in from a search engine's crawl date.

Only a date introduced as the document's own ("dated", "Date:", "issued on",
"as on") is taken as its publication date; any other date on the page may be
a deadline, an effective date or a reference to another circular.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional

__all__ = ["DocumentFacts", "read_pdf_facts", "parse_date", "first_pages_text"]

_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"], start=1)}
_MONTHS.update({k[:3]: v for k, v in list(_MONTHS.items())})
_MONTHS["sept"] = 9

_NUMERIC = r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})"
_DMY = r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})"
_MDY = r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})"
_ANY_DATE = f"(?:{_NUMERIC}|{_DMY}|{_MDY})"
_OWN_DATE = re.compile(r"\b(?:dated|date\s*[:\-]|issued\s+on|as\s+on|dt\.?)\s*[:\-]?\s*" + _ANY_DATE, re.I)

_REFERENCE = re.compile(
    r"\b((?:F\.?\s*)?No\.?\s*[:\-]?\s*[A-Z0-9][A-Za-z0-9./()\-]{3,60}|"
    r"RBI/\d{4}-\d{2,4}/\d+|[A-Z]{2,}\.[A-Z0-9.]+\.No\.?[A-Za-z0-9./\-]+)")
_END = r"(?=\s*(?:\n|,|\.|$|Government|New Delhi|Krishi|Shastri|\())"
#: Most specific first: a ministry or department names the issuer better than
#: the "Government of India" line printed above it.
_AUTHORITIES = [re.compile(p + _END) for p in (
    r"\b(Ministry of [A-Z][A-Za-z,&'\- ]{3,70}?)",
    r"\b(Department of [A-Z][A-Za-z,&'\- ]{3,70}?)",
    r"\b(Reserve Bank of India|[A-Z][A-Za-z ]{3,40} (?:Commission|Authority|Board) of India)",
    r"\b(Government of [A-Z][a-z]+(?: [A-Z][a-z]+)?)",
)]
_TYPE_WORDS = [("master direction", "master_direction"), ("master circular", "circular"), ("circular", "circular"),
               ("notification", "notification"), ("gazette", "notification"), ("guideline", "guideline"),
               ("scheme", "scheme"), ("office memorandum", "order"), ("order", "order"),
               ("amendment", "amendment")]


def parse_date(groups: List[Optional[str]]) -> Optional[date]:
    """Groups from ``_ANY_DATE`` (9 groups, one alternative filled) -> a date."""
    g = list(groups) + [None] * (9 - len(groups))
    try:
        if g[0]:
            d, m, y = int(g[0]), int(g[1]), int(g[2])
        elif g[3]:
            d, m, y = int(g[3]), _MONTHS.get(g[4].lower()[:4].rstrip(".")) or _MONTHS.get(g[4].lower()[:3]), int(g[5])
        else:
            m, d, y = _MONTHS.get(g[6].lower()[:4]) or _MONTHS.get(g[6].lower()[:3]), int(g[7]), int(g[8])
        if not m:
            return None
        value = date(y, m, d)
    except (TypeError, ValueError):
        return None
    return value if date(1950, 1, 1) <= value <= date.today() else None


@dataclass
class DocumentFacts:
    page_count: int
    text_chars: int
    title: Optional[str] = None
    publication_date: Optional[date] = None
    reference_no: Optional[str] = None
    authority: Optional[str] = None
    document_type: str = "other"
    basis: Dict[str, str] = field(default_factory=dict)


def first_pages_text(content: bytes, pages: int = 2) -> (int, str):
    from pypdf import PdfReader  # the project's pinned extractor

    reader = PdfReader(io.BytesIO(content))
    texts = []
    for page in list(reader.pages)[:pages]:
        try:
            texts.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - one bad page is not a bad document
            texts.append("")
    return len(reader.pages), "\n".join(texts)


def _title(text: str) -> Optional[str]:
    for line in (l.strip() for l in text.splitlines()):
        words = line.split()
        if 4 <= len(words) <= 25 and not re.match(r"^(government of|ministry of|department of|no\.|f\.? ?no|dated|date)",
                                                  line, re.I) and sum(c.isalpha() for c in line) > len(line) * 0.6:
            return line[:200]
    return None


def read_pdf_facts(content: bytes) -> DocumentFacts:
    page_count, text = first_pages_text(content)
    facts = DocumentFacts(page_count=page_count, text_chars=len(text.strip()))
    if not text.strip():
        return facts
    head = text[:4000]
    m = _OWN_DATE.search(head)
    if m:
        facts.publication_date = parse_date(list(m.groups()))
        if facts.publication_date:
            facts.basis["publication_date"] = "document_text"
    ref = _REFERENCE.search(head)
    if ref and any(c.isdigit() for c in ref.group(1)):
        facts.reference_no = re.sub(r"\s+", " ", ref.group(1)).strip()[:80]
        facts.basis["reference_no"] = "document_text"
    auth = next((m for m in (rx.search(head) for rx in _AUTHORITIES) if m), None)
    if auth:
        facts.authority = re.sub(r"\s+", " ", auth.group(1)).strip(" ,.")
        facts.basis["authority"] = "document_text"
    facts.title = _title(head)
    if facts.title:
        facts.basis["title"] = "document_text"
    lowered = head.lower()
    facts.document_type = next((t for w, t in _TYPE_WORDS if w in lowered), "other")
    return facts
