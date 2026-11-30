"""Retrieval chunks: well-sized search units built over the stored clauses.

Why this layer exists
---------------------
Clause segmentation answers "where does each provision start", which is the
right unit for storage, comparison and citation. It is the wrong unit for
search. Measured on the application database, 83% of one circular's clauses
were under 120 characters (table rows, bare headings) while another document
held a single 14,100-character clause, far past what the embedding model reads.
A 40-character heading cannot answer anything, and it can still outrank the
paragraph that does.

So retrieval runs on *chunks*: neighbouring clauses merged up to a target size,
and oversized clauses split on sentence or line boundaries.

What does not change
--------------------
Nothing stored is rewritten. A chunk keeps a list of the original clauses it
covers (``metadata["members"]``), each with its own id, text and pages, and
the citation verifier resolves every citation back to one of those. A reader
is only ever shown a real clause id with a quote that is verbatim in it.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from rag_module.core.models import ClauseSegment, PageProvenance

__all__ = [
    "build_chunks",
    "is_chunk",
    "public_segment",
    "TARGET_CHARS",
    "MAX_CHARS",
    "OVERLAP_CHARS",
]

#: A chunk stops growing once the next clause would push it past this.
TARGET_CHARS = 900
#: No chunk's body exceeds this. With the context header it stays inside the
#: 512 tokens multilingual-e5-small reads.
MAX_CHARS = 1400
#: Shared tail between the pieces of a split clause, so a sentence on the cut
#: is whole in at least one of them.
OVERLAP_CHARS = 150
#: A chunk this large may close early when the next clause opens a new
#: top-level section.
_MIN_BEFORE_SECTION_BREAK = 350
#: Clauses shorter than this that look like headings label what follows.
_HEADING_CHARS = 120

_BREAKS = re.compile(r"(?<=[.;:?!।])\s+|\n+")


def is_chunk(segment: ClauseSegment) -> bool:
    return bool((segment.metadata or {}).get("members"))


def _split_text(text: str) -> List[str]:
    """Cut an oversized clause into overlapping windows on natural boundaries."""
    if len(text) <= MAX_CHARS:
        return [text]
    pieces: List[str] = []
    start = 0
    while start < len(text):
        end = min(start + MAX_CHARS, len(text))
        if end < len(text):
            window = text[start:end]
            cut = None
            for match in _BREAKS.finditer(window):
                if match.start() >= TARGET_CHARS // 2:
                    cut = match.end()
            if cut is None:
                space = window.rfind(" ")
                cut = space + 1 if space > TARGET_CHARS // 2 else len(window)
            end = start + cut
        piece = text[start:end].strip()
        if piece:
            pieces.append(piece)
        if end >= len(text):
            break
        # Step back for the overlap, then forward to a word boundary.
        back = max(end - OVERLAP_CHARS, start + 1)
        space = text.find(" ", back, end)
        start = space + 1 if space != -1 else end
    return pieces


def _looks_like_heading(segment: ClauseSegment) -> bool:
    text = segment.text.strip()
    if len(text) > _HEADING_CHARS or text.endswith((".", ";", ",")):
        return False
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 4


def _member(segment: ClauseSegment, text: str) -> Dict[str, Any]:
    return {
        "clause_id": segment.clause_id,
        "text": text,
        "page_start": segment.page_start,
        "page_end": segment.page_end,
        "pages": segment.pages,
        "clause_number": segment.clause_number,
        "heading": segment.heading,
        "segment_type": segment.segment_type,
    }


def _make_chunk(
    group: Sequence[Tuple[ClauseSegment, str]],
    index: int,
    section: Optional[str],
    document_title: Optional[str],
) -> ClauseSegment:
    first = group[0][0]
    members = [_member(segment, text) for segment, text in group]
    pages: Dict[int, PageProvenance] = {}
    for segment, _ in group:
        for page in segment.pages:
            pages.setdefault(page.page_number, page)

    header = [part for part in (document_title, section) if part]
    metadata = {
        **(first.metadata or {}),
        "members": members,
        # Searched, never shown or cited: it tells the index which document and
        # section a passage belongs to when the passage itself does not say.
        "search_prefix": " . ".join(header),
    }
    numbered = next((s for s, _ in group if s.clause_number), first)
    headed = next((s for s, _ in group if s.heading), None)
    return ClauseSegment(
        document_id=first.document_id,
        version_id=first.version_id,
        # Unique per chunk; replaced by a real clause id before it leaves the
        # pipeline (see ``public_segment``).
        clause_id=f"{first.clause_id}#{index}",
        fingerprint=f"{first.fingerprint}#{index}",
        ordinal=first.ordinal,
        segment_type=first.segment_type,
        text="\n".join(text for _, text in group),
        page_start=min(s.page_start for s, _ in group),
        page_end=max(s.page_end for s, _ in group),
        pages=[pages[n] for n in sorted(pages)],
        clause_number=numbered.clause_number,
        heading=headed.heading if headed else None,
        segmentation_method=first.segmentation_method,
        offset_basis=first.offset_basis,
        level=first.level,
        marker_style=first.marker_style,
        parent_clause_id=first.parent_clause_id,
        metadata=metadata,
    )


def build_chunks(
    segments: Sequence[ClauseSegment],
    document_titles: Optional[Dict[str, str]] = None,
) -> List[ClauseSegment]:
    """Merge small clauses and split large ones, document by document.

    Order is preserved and every character of every clause lands in at least one
    chunk, so chunking can never make a provision unsearchable.
    """
    titles = document_titles or {}
    ordered = sorted(segments, key=lambda s: (s.document_id, s.version_id, s.ordinal))
    chunks: List[ClauseSegment] = []

    group: List[Tuple[ClauseSegment, str]] = []
    size = 0
    section: Optional[str] = None
    group_section: Optional[str] = None
    current_doc: Optional[Tuple[str, str]] = None
    counter = 0

    def flush() -> None:
        nonlocal group, size, counter
        if group:
            counter += 1
            first = group[0][0]
            title = titles.get(first.document_id) or (first.metadata or {}).get("document_title")
            chunks.append(_make_chunk(group, counter, group_section, title))
        group, size = [], 0

    for segment in ordered:
        key = (segment.document_id, segment.version_id)
        if key != current_doc:
            flush()
            current_doc, section = key, None

        heading_like = _looks_like_heading(segment)
        new_section = heading_like or (segment.level == 0 and bool(segment.heading))
        if new_section and size >= _MIN_BEFORE_SECTION_BREAK:
            flush()
        if new_section:
            section = (segment.heading or segment.text).strip()[:_HEADING_CHARS]

        for piece in _split_text(segment.text.strip()):
            if group and size + len(piece) > TARGET_CHARS:
                # A trailing heading belongs with what it introduces.
                carried: List[Tuple[ClauseSegment, str]] = []
                if len(group) > 1 and _looks_like_heading(group[-1][0]):
                    carried = [group.pop()]
                flush()
                if carried:
                    group = carried
                    size = len(carried[0][1])
                    group_section = section
            if not group:
                group_section = section
            group.append((segment, piece))
            size += len(piece) + 1
    flush()
    return chunks


def public_segment(chunk: ClauseSegment, clause_id: Optional[str] = None) -> ClauseSegment:
    """The chunk as the outside world sees it: under a real clause's id.

    The text and page range stay the chunk's (it is what the model was given).
    ``clause_id`` selects which member the id, number and heading come from;
    by default the first one.
    """
    if not is_chunk(chunk):
        return chunk
    members = chunk.metadata["members"]
    member = next((m for m in members if m["clause_id"] == clause_id), members[0])
    metadata = {k: v for k, v in chunk.metadata.items() if k not in ("members", "search_prefix")}
    metadata["member_clause_ids"] = [m["clause_id"] for m in members]
    return ClauseSegment(
        document_id=chunk.document_id,
        version_id=chunk.version_id,
        clause_id=member["clause_id"],
        fingerprint=chunk.fingerprint,
        ordinal=chunk.ordinal,
        segment_type=member["segment_type"],
        text=chunk.text,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        pages=chunk.pages,
        clause_number=member["clause_number"],
        heading=member["heading"],
        segmentation_method=chunk.segmentation_method,
        offset_basis=chunk.offset_basis,
        level=chunk.level,
        marker_style=chunk.marker_style,
        parent_clause_id=chunk.parent_clause_id,
        metadata=metadata,
    )
