"""Search providers: the curated registry, and Tavily restricted to government domains.

Only the person's own search words are sent to Tavily -- never their profile,
name or contact. Results are cached for six hours per query, and each account
may run a bounded number of searches per ten minutes.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from backend.app.discovery.official import is_official_url

logger = logging.getLogger("niyamsetu.discovery")

__all__ = ["SearchHit", "search_registry", "TavilySearch", "tavily_from_env", "RateLimited", "rate_limit",
           "GOVERNMENT_DOMAINS"]

#: Passed to Tavily's ``include_domains``; results are filtered again here.
GOVERNMENT_DOMAINS = ["gov.in", "nic.in", "rbi.org.in", "nabard.org"]

CACHE_TTL = 6 * 3600
WINDOW_SECONDS = 600
MAX_SEARCHES_PER_WINDOW = 20


@dataclass
class SearchHit:
    url: str
    title: str
    snippet: str = ""
    found_via: str = "registry"
    published_hint: Optional[str] = None      # a provider's crawl date: shown as a hint, never stored as the date
    registry: Optional[Dict[str, object]] = None
    score: float = 0.0


def _tokens(text: str) -> List[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower().replace("-", " ")) if len(t) > 1]


def search_registry(query: str, limit: int = 5) -> List[SearchHit]:
    """Word overlap with each curated source's title, short name and tags."""
    from rag_module.external.registry import OFFICIAL_SOURCES

    # Words that name half the registry ("PM", "Yojana", "India") would match
    # PM-KISAN to PM-USP; only the distinguishing words count.
    words = set(_tokens(query)) - {"latest", "new", "current", "guidelines", "guideline", "scheme", "schemes",
                                   "policy", "the", "of", "for", "pm", "pradhan", "mantri", "yojana", "india",
                                   "government", "national", "official", "document", "pdf", "operational"}
    if not words:
        return []
    hits = []
    for src in OFFICIAL_SOURCES:
        hay = set(_tokens(f"{src.get('title')} {src.get('short')} {src.get('tags', '')}"))
        overlap = len(words & hay)
        if overlap:
            hits.append(SearchHit(url=str(src["url"]), title=str(src["title"]), snippet=str(src.get("summary") or ""),
                                  found_via="registry", registry=src, score=overlap / len(words)))
    hits.sort(key=lambda h: -h.score)
    return [h for h in hits if h.score >= 0.34][:limit]


class TavilySearch:
    name = "tavily"
    endpoint = "https://api.tavily.com/search"

    def __init__(self, api_key: str, *, client: Optional[httpx.Client] = None, timeout: float = 15.0) -> None:
        self._key = api_key
        self._client = client
        self._timeout = timeout

    def search(self, query: str, limit: int = 8) -> List[SearchHit]:
        body = {"query": query, "search_depth": "basic", "max_results": min(limit, 10),
                "include_domains": GOVERNMENT_DOMAINS, "include_answer": False}
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        client = self._client or httpx.Client(timeout=self._timeout)
        try:
            response = client.post(self.endpoint, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"search service unreachable ({type(exc).__name__})") from None
        finally:
            if self._client is None:
                client.close()
        if response.status_code in (401, 403):
            raise RuntimeError("search service rejected the API key")
        if response.status_code == 429 or response.status_code == 432:
            raise RuntimeError("search service quota or rate limit reached")
        if response.status_code >= 400:
            raise RuntimeError(f"search service answered HTTP {response.status_code}")
        hits = []
        for r in (response.json() or {}).get("results") or []:
            url = str(r.get("url") or "")
            hits.append(SearchHit(url=url, title=str(r.get("title") or urlparse(url).path.rsplit("/", 1)[-1])[:250],
                                  snippet=re.sub(r"\s+", " ", str(r.get("content") or ""))[:400],
                                  found_via="tavily", published_hint=r.get("published_date"),
                                  score=float(r.get("score") or 0.0)))
        return hits


def tavily_from_env() -> Optional[TavilySearch]:
    try:
        from backend.app.db.config import load_dotenv

        load_dotenv()
    except Exception:  # noqa: BLE001
        pass
    key = os.environ.get("TAVILY_API_KEY", "").strip()
    return TavilySearch(key) if key else None


# --------------------------------------------------------------- limits & cache

class RateLimited(RuntimeError):
    pass


_windows: Dict[str, Deque[float]] = {}
_cache: Dict[str, Tuple[float, List[SearchHit]]] = {}
_lock = threading.Lock()


def rate_limit(key: str, *, now: Optional[float] = None, limit: int = MAX_SEARCHES_PER_WINDOW) -> None:
    now = now or time.time()
    with _lock:
        window = _windows.setdefault(key, deque())
        while window and now - window[0] > WINDOW_SECONDS:
            window.popleft()
        if len(window) >= limit:
            raise RateLimited("Too many searches in a short time. Please wait a few minutes.")
        window.append(now)


def cached(query: str) -> Optional[List[SearchHit]]:
    with _lock:
        hit = _cache.get(query.strip().lower())
        return hit[1] if hit and time.time() - hit[0] < CACHE_TTL else None


def store(query: str, hits: List[SearchHit]) -> None:
    with _lock:
        _cache[query.strip().lower()] = (time.time(), hits)
        if len(_cache) > 500:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:100]:
                _cache.pop(k, None)


def official_only(hits: List[SearchHit]) -> Tuple[List[SearchHit], int]:
    kept = [h for h in hits if is_official_url(h.url)]
    return kept, len(hits) - len(kept)
