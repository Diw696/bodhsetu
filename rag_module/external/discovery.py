"""Find evidence outside the stored documents, and shape it like a clause.

The central idea: an external passage becomes a ``ClauseSegment`` with its URL,
title, as-of date and access time in ``metadata``. From then on the existing
machinery -- context building, ``[S1]`` markers, the citation verifier that
checks a quote is a verbatim substring -- applies unchanged. There is no second,
weaker citation path for outside material.

Two tiers (see ``registry.py``):

* **official** -- curated government PDFs, read page by page, split into chunks
  and ranked with the same BM25 the stored corpus uses.
* **background** -- Wikipedia summaries, for "what is this scheme". Labelled as
  not authoritative, and never allowed to settle eligibility.

Privacy: the only things sent to a third party are topic words ("farmer income
support scheme"). The user's state, age, income, name and contact stay here.
Every failure is caught and reported as a note; a dead network degrades Ask to
"nothing found", never to an error page.
"""

from __future__ import annotations

import hashlib
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional
import time
from urllib.parse import quote, urlencode

from rag_module.core.models import ClauseSegment, PageProvenance, RetrievedPassage
from rag_module.external.fetch import (
    ExternalFetchError,
    contact,
    FetchedDocument,
    fetch_pdf_pages,
    get_json,
    now_iso,
)
from rag_module.external.registry import OFFICIAL_SOURCES, WIKIPEDIA_HOST, WIKIPEDIA_TOPICS
from rag_module.personalization import (
    clean_profile,
    occupation_key,
    strip_intent_words,
    topic_terms,
)
from rag_module.retrieval.bm25_retriever import BM25Retriever

logger = logging.getLogger(__name__)

__all__ = ["ExternalDiscovery", "ExternalResult", "chunk_page"]

#: Tag words too common to mean "the user asked for this scheme": a student
#: asking about a "loan" has not asked for the farmers' Kisan Credit Card.
GENERIC_TAG_WORDS = frozenset({
    "farmer", "farmers", "student", "students", "income", "support", "loan", "loans",
    "credit", "interest", "bank", "banking", "agriculture", "insurance", "cover", "claim",
    "limit", "eligibility", "exclusion", "beneficiary", "short", "term", "cash", "transfer",
    "pension", "savings", "scheme", "women", "woman", "worker", "workers", "job", "jobs",
    "youth", "young", "business", "account", "old", "age", "monthly", "education",
    "college", "university", "company", "companies", "start", "rural", "mission",
    "welfare", "skills", "employment", "career", "retirement", "contribution", "faq",
})

CHUNK_CHARS = 900
MIN_CHUNK_CHARS = 120
MAX_OFFICIAL_DOCS = 3


@dataclass
class ExternalResult:
    """What discovery found, and what it could not read."""

    passages: List[RetrievedPassage] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    sources: List[Dict[str, Any]] = field(default_factory=list)
    search_text: str = ""

    @property
    def has_official(self) -> bool:
        return any(
            p.segment.metadata.get("authority") == "official" for p in self.passages
        )


def chunk_page(text: str, size: int = CHUNK_CHARS) -> List[tuple]:
    """Split one page into ``(start, end)`` windows that end on a sentence if possible."""
    spans: List[tuple] = []
    n = len(text)
    pos = 0
    while pos < n:
        end = min(pos + size, n)
        if end < n:
            cut = max(text.rfind(". ", pos + size // 2, end), text.rfind("; ", pos + size // 2, end))
            if cut == -1:
                cut = text.rfind(" ", pos + size // 2, end)
            if cut != -1:
                end = cut + 1
        window = text[pos:end]
        start = pos + (len(window) - len(window.lstrip()))
        stop = pos + len(window.rstrip())
        if stop - start >= MIN_CHUNK_CHARS:
            spans.append((start, stop))
        pos = end
    return spans


def _stable_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:10]


class ExternalDiscovery:
    """Official-document and Wikipedia lookup, shaped as retrievable passages."""

    def __init__(
        self,
        *,
        fetch_pdf: Callable[[str], FetchedDocument] = fetch_pdf_pages,
        fetch_json: Callable[[str], Any] = get_json,
        sources: Optional[List[Dict[str, object]]] = None,
        use_wikipedia: bool = True,
        wikipedia_without_contact: bool = False,
    ) -> None:
        #: Only tests set this (they inject a fake fetcher and send nothing).
        self._wikipedia_without_contact = wikipedia_without_contact
        self._fetch_pdf = fetch_pdf
        self._fetch_json = fetch_json
        self._sources = list(sources if sources is not None else OFFICIAL_SOURCES)
        self._use_wikipedia = use_wikipedia
        self._wiki_cache: Dict[str, Any] = {}

    # ------------------------------------------------------------ public

    def describe(self) -> Dict[str, Any]:
        """For the status endpoint: what this layer can read."""
        return {
            "official_sources": [
                {"id": s["id"], "title": s["title"], "publisher": s["publisher"], "as_of": s["as_of"]}
                for s in self._sources
            ],
            "wikipedia": self._use_wikipedia and contact() is not None,
            "myscheme": "not configured - the portal's API requires a key",
        }

    def discover(
        self, question: str, profile: Optional[Mapping[str, str]] = None, *, limit: int = 6
    ) -> ExternalResult:
        profile = clean_profile(profile or {})
        distinctive = strip_intent_words(question)
        topic = topic_terms(question, profile)
        search_text = " ".join(x for x in (distinctive, topic) if x).strip() or question
        result = ExternalResult(search_text=search_text)

        official = self._official_passages(question, search_text, profile, limit, result)
        if not official and not topic:
            # Nothing official matches and the question is not about the user's
            # situation: do not go looking for an encyclopaedia answer to
            # something the product has no business answering.
            result.notes.append("no permitted source covers this question")
            return result
        background = self._wikipedia_passages(question, distinctive, profile, result)

        merged: List[RetrievedPassage] = []
        for passage in official + background:
            merged.append(
                RetrievedPassage(
                    segment=passage.segment,
                    score=passage.score,
                    rank=len(merged) + 1,
                    retrieval_method=passage.retrieval_method,
                )
            )
        result.passages = merged
        return result

    def names_topic(self, terms) -> bool:
        """Whether any of these words is a scheme topic in the registry ("kisan").

        Used with the corpus's *unseen* words: only when the word the stored
        documents lack is the scheme's own name is going outside justified --
        not when it is an incidental word like "excluded".
        """
        tag_words = set()
        for source in self._sources:
            tag_words.update(str(source["tags"]).lower().split())
        return any(t.lower() in tag_words - GENERIC_TAG_WORDS for t in (terms or []))

    def covers(self, question: str, profile: Optional[Mapping[str, str]] = None) -> bool:
        """Whether a curated official source plausibly covers this question."""
        return bool(self._pick_sources(question, clean_profile(profile or {})))

    # ----------------------------------------------------------- official

    def _pick_sources(
        self, question: str, profile: Mapping[str, str]
    ) -> List[Dict[str, object]]:
        """Official sources worth reading for this person and this question.

        A source qualifies when the user *named* its topic (two distinctive
        words match its tags, or one does and it is meant for their
        occupation), or when the question is pure intent ("what is best for
        me") and the source is meant for their occupation. Generic words --
        "loan", "income", "support" -- never qualify a source on their own:
        that is how a student was once offered a farmers' credit scheme.
        """
        named = set(re.findall(r"[a-z][a-z-]+", strip_intent_words(question).lower()))
        has_occupation = bool(profile.get("primary_occupation"))
        key = occupation_key(profile)
        picked = []
        for source in self._sources:
            tags = set(str(source["tags"]).lower().split())
            hits = len(named & tags)
            audiences = [str(a) for a in (source.get("audiences") or [])]
            meant_for_them = key in audiences
            specific = named & (tags - GENERIC_TAG_WORDS)
            if named:
                # A scheme's own word ("internship", "mudra", "kisan") is a request
                # for it whoever asks. Someone without a stated occupation has
                # nothing to contradict.
                ok = bool(specific) or hits >= 2 or (
                    hits >= 1 and (meant_for_them or not has_occupation)
                )
            else:
                ok = meant_for_them
            if ok:
                picked.append((hits, source))
        picked.sort(key=lambda pair: -pair[0])
        return [source for _, source in picked[:MAX_OFFICIAL_DOCS]]

    def _official_passages(
        self,
        question: str,
        search_text: str,
        profile: Mapping[str, str],
        limit: int,
        result: ExternalResult,
    ) -> List[RetrievedPassage]:
        chosen = self._pick_sources(question, profile)
        if not chosen:
            return []

        def load(source: Dict[str, object]):
            try:
                return source, self._fetch_pdf(str(source["url"])), None
            except ExternalFetchError as exc:
                return source, None, str(exc)

        with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
            loaded = list(pool.map(load, chosen))

        segments: List[ClauseSegment] = []
        for source, doc, error in loaded:
            if doc is None:
                result.notes.append(f"{source['title']}: {error}")
                continue
            segments.extend(self._segments_for(source, doc))
            result.sources.append(_source_summary(source, doc.fetched_at, "official"))

        if not segments:
            return []
        retriever = BM25Retriever()
        retriever.index(segments)
        hits = retriever.retrieve(search_text, top_k=limit)
        return [
            RetrievedPassage(
                segment=h.segment, score=h.score, rank=h.rank,
                retrieval_method="external_official",
            )
            for h in hits
            if h.score > 0
        ]

    def _segments_for(self, source: Dict[str, object], doc: FetchedDocument) -> List[ClauseSegment]:
        out: List[ClauseSegment] = []
        document_id = f"EXT-{str(source['id']).upper()}"
        ordinal = 0
        for page_number, page_text in enumerate(doc.pages, start=1):
            for start, end in chunk_page(page_text):
                ordinal += 1
                text = page_text[start:end]
                out.append(
                    ClauseSegment(
                        document_id=document_id,
                        version_id="EXT",
                        clause_id=f"{document_id}-P{page_number}-{_stable_id(text)}",
                        fingerprint=_stable_id(document_id, text),
                        ordinal=ordinal,
                        segment_type="external",
                        text=text,
                        page_start=page_number,
                        page_end=page_number,
                        pages=[PageProvenance(page_number, start, end)],
                        metadata={
                            "source_kind": "external",
                            "authority": "official",
                            "document_title": str(source["title"]),
                            "publisher": str(source["publisher"]),
                            "source_url": str(source["url"]),
                            "as_of": str(source["as_of"]),
                            "accessed_at": doc.fetched_at,
                        },
                    )
                )
        return out

    # ---------------------------------------------------------- wikipedia

    def _wikipedia_passages(
        self,
        question: str,
        distinctive: str,
        profile: Mapping[str, str],
        result: ExternalResult,
    ) -> List[RetrievedPassage]:
        """Background reading: the user's topic plus their occupation's schemes.

        Queries are the words the user typed (minus intent filler) and the
        curated per-occupation topics in ``WIKIPEDIA_TOPICS`` -- never the
        user's state, age or income. Each query takes Wikipedia's best match;
        the matched articles' introductions are chunked and ranked against the
        question with BM25, and the best few are kept. Everything is labelled
        "background, not official" all the way to the screen.
        """
        if not self._use_wikipedia:
            return []
        if contact() is None and not self._wikipedia_without_contact:
            result.notes.append(
                "Wikipedia not used: set NIYAMSETU_EXTERNAL_CONTACT (a URL or "
                "e-mail) as Wikimedia's user-agent policy requires"
            )
            return []

        queries: List[str] = []
        if distinctive:
            queries.append(f"{distinctive} India scheme")
        if not distinctive or topic_terms(question, profile):
            queries.extend(WIKIPEDIA_TOPICS.get(occupation_key(profile), [])[:3])
        if not queries:
            return []

        page_ids: List[int] = []
        for query in queries:
            try:
                found = self._wiki_api(
                    {"action": "query", "list": "search", "srsearch": query[:120],
                     "srlimit": 1, "format": "json", "formatversion": 2}
                )
            except ExternalFetchError as exc:
                result.notes.append(f"Wikipedia: {exc}")
                return []
            for hit in ((found.get("query") or {}).get("search") or [])[:1]:
                if hit.get("pageid") and hit["pageid"] not in page_ids:
                    page_ids.append(int(hit["pageid"]))
        if not page_ids:
            return []

        try:
            pages = self._wiki_api(
                {"action": "query", "prop": "extracts|info", "inprop": "url",
                 "explaintext": 1, "exintro": 1, "format": "json", "formatversion": 2,
                 "pageids": "|".join(str(pid) for pid in page_ids[:5])}
            )
        except ExternalFetchError as exc:
            result.notes.append(f"Wikipedia: {exc}")
            return []

        accessed = now_iso()
        segments: List[ClauseSegment] = []
        for page in (pages.get("query") or {}).get("pages") or []:
            text = re.sub(r"\s+", " ", str(page.get("extract") or "")).strip()
            if len(text) < MIN_CHUNK_CHARS:
                continue
            title = str(page.get("title") or "")
            url = str(page.get("fullurl") or f"https://{WIKIPEDIA_HOST}/wiki/{quote(title)}")
            revised = str(page.get("touched") or "")[:10]
            document_id = f"EXT-WIKIPEDIA-{_stable_id(title)}"
            for n, (start, end) in enumerate(chunk_page(text), start=1):
                chunk = text[start:end]
                segments.append(
                    ClauseSegment(
                        document_id=document_id,
                        version_id="EXT",
                        clause_id=f"{document_id}-P1-{_stable_id(chunk)}",
                        fingerprint=_stable_id(document_id, chunk),
                        ordinal=n,
                        segment_type="external",
                        text=chunk,
                        page_start=1,
                        page_end=1,
                        pages=[PageProvenance(1, start, end)],
                        metadata={
                            "source_kind": "external",
                            "authority": "background",
                            "document_title": f"{title} (Wikipedia)",
                            "publisher": "Wikipedia",
                            "source_url": url,
                            "as_of": f"article as of {revised}" if revised else "date not given",
                            "accessed_at": accessed,
                        },
                    )
                )
            result.sources.append(
                {
                    "title": f"{title} (Wikipedia)",
                    "publisher": "Wikipedia",
                    "url": url,
                    "authority": "background",
                    "as_of": f"article as of {revised}" if revised else "date not given",
                    "accessed_at": accessed,
                }
            )
        if not segments:
            return []

        retriever = BM25Retriever()
        retriever.index(segments)
        query_text = " ".join(x for x in (question, distinctive, topic_terms(question, profile)) if x)
        hits = [h for h in retriever.retrieve(query_text, top_k=3) if h.score > 0]
        if not hits:
            # Nothing lexically closer than anything else: the first chunk of
            # each article is its own definition, which is what background is for.
            seen, hits = set(), []
            for seg in segments:
                if seg.document_id not in seen:
                    seen.add(seg.document_id)
                    hits.append(RetrievedPassage(segment=seg, score=0.0, rank=len(hits) + 1,
                                                 retrieval_method="external_background"))
            hits = hits[:3]
        return [
            RetrievedPassage(segment=h.segment, score=h.score, rank=h.rank,
                             retrieval_method="external_background")
            for h in hits
        ]

    def _wiki_api(self, params: Dict[str, Any]) -> Any:
        """One call to the MediaWiki action API, remembered for six hours."""
        url = f"https://{WIKIPEDIA_HOST}/w/api.php?{urlencode(params)}"
        cached = self._wiki_cache.get(url)
        if cached and time.time() - cached[0] < 6 * 3600:
            return cached[1]
        value = self._fetch_json(url)
        self._wiki_cache[url] = (time.time(), value)
        return value


def _source_summary(source: Dict[str, object], accessed_at: str, authority: str) -> Dict[str, Any]:
    return {
        "title": str(source["title"]),
        "publisher": str(source["publisher"]),
        "url": str(source["url"]),
        "authority": authority,
        "as_of": str(source["as_of"]),
        "accessed_at": accessed_at,
    }
