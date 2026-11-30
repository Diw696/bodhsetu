"""Remember passage vectors between runs.

Embedding the corpus on a CPU took 60-120 seconds, on every start of the
server, and until it finished Ask ran on keywords alone and refused questions it
could answer. A passage's vector depends only on the model and the text, so it
is stored once and reused; only new or changed passages are embedded again.

Queries are never cached: they are cheap, and a cache of what people asked
would be a record of it.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from array import array
from pathlib import Path
from typing import Dict, List

from rag_module.core.interfaces import BaseEmbedder

logger = logging.getLogger(__name__)

__all__ = ["CachingEmbedder"]


class CachingEmbedder(BaseEmbedder):
    """An embedder with an on-disk cache of passage vectors (stdlib sqlite)."""

    def __init__(self, inner: BaseEmbedder, path: Path, *, model_id: str) -> None:
        self.inner = inner
        self.path = Path(path)
        self.model_id = model_id
        self.hits = 0
        self.misses = 0

    @property
    def dimension(self) -> int:
        return self.inner.dimension

    def embed_query(self, query: str) -> List[float]:
        return self.inner.embed_query(query)

    def _key(self, text: str) -> str:
        return hashlib.sha256(f"{self.model_id}\x00{text}".encode("utf-8")).hexdigest()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, v BLOB NOT NULL)")
        return db

    def embed_texts(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        keys = [self._key(t) for t in texts]
        found: Dict[str, List[float]] = {}
        try:
            db = self._connect()
        except (sqlite3.Error, OSError) as exc:
            logger.warning("embedding cache unavailable (%s)", type(exc).__name__)
            return self.inner.embed_texts(texts)
        try:
            for start in range(0, len(keys), 500):
                batch = keys[start:start + 500]
                query = f"SELECT key, v FROM vectors WHERE key IN ({','.join('?' * len(batch))})"
                for key, blob in db.execute(query, batch):
                    values = array("d")
                    values.frombytes(blob)
                    if len(values) == self.dimension:
                        found[key] = values.tolist()

            missing = {k: t for k, t in zip(keys, texts) if k not in found}
            self.hits += len(texts) - len(missing)
            self.misses += len(missing)
            if missing:
                vectors = self.inner.embed_texts(list(missing.values()))
                if len(vectors) != len(missing):
                    raise ValueError("embedder returned the wrong number of vectors")
                found.update(zip(missing, vectors))
                with db:
                    db.executemany(
                        "INSERT OR REPLACE INTO vectors (key, v) VALUES (?, ?)",
                        [(k, array("d", found[k]).tobytes()) for k in missing],
                    )
        finally:
            db.close()
        return [found[k] for k in keys]
