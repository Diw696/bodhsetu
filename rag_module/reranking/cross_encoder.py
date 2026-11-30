"""Reranking: read each candidate *with* the question and reorder them.

BM25 and the dense retriever score a passage without ever reading it beside the
question: one counts words, the other compares two vectors made separately. A
cross-encoder reads the pair together, which is far more discriminating and far
too slow to run over a corpus -- so it only reorders the best few candidates the
retrievers found. It can move the right passage up; it cannot find one that
retrieval missed.

The model is loaded from the local Hugging Face cache only. It is never fetched
during a request, and if it is missing, Ask runs without reranking.
"""

from __future__ import annotations

import logging
from typing import Any, List, Optional, Sequence, Tuple

from rag_module.core.models import RetrievedPassage
from rag_module.retrieval.hybrid_retriever import rrf_score

logger = logging.getLogger(__name__)

__all__ = ["CrossEncoderReranker", "rerank", "DEFAULT_RERANK_MODEL", "RERANK_POOL", "RERANK_MODES"]

#: English only; Apache-2.0; about 90 MB. Hinglish reaches it translated.
DEFAULT_RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
#: The exact version measured. Pinned so an upstream change cannot silently
#: alter results.
DEFAULT_RERANK_REVISION = "233902d25c440f23af6f7d6e94d2946bac0bee0a"
#: How many fused candidates are read. Cost is linear in this.
RERANK_POOL = 20
#: "blend" fuses the reranker's order with retrieval's; "replace" trusts it alone.
RERANK_MODES = ("blend", "replace")


class CrossEncoderReranker:
    """A sentence-transformers cross-encoder, from local files."""

    def __init__(
        self,
        model_name: str = DEFAULT_RERANK_MODEL,
        *,
        device: str = "cpu",
        model: Optional[Any] = None,
    ) -> None:
        self.model_name = model_name
        if model is None:
            from sentence_transformers import CrossEncoder

            model = CrossEncoder(
                model_name,
                device=device,
                revision=(DEFAULT_RERANK_REVISION
                          if model_name == DEFAULT_RERANK_MODEL else None),
                local_files_only=True,
            )
        self._model = model

    def score(self, query: str, texts: Sequence[str]) -> List[float]:
        if not texts:
            return []
        values = self._model.predict(
            [(query, text) for text in texts], show_progress_bar=False
        )
        return [float(v) for v in values]


def _passage_text(passage: RetrievedPassage) -> str:
    segment = passage.segment
    prefix = str((segment.metadata or {}).get("search_prefix") or "")
    return f"{prefix}\n{segment.text}" if prefix else segment.text


def rerank(
    reranker: Any,
    query: str,
    detailed: Sequence[Tuple[RetrievedPassage, dict]],
    *,
    top_k: int,
    mode: str = "blend",
    rrf_k: int = 60,
) -> List[Tuple[RetrievedPassage, dict]]:
    """Reorder ``(passage, fusion detail)`` pairs and keep the best ``top_k``.

    A reranker failure returns retrieval's own order: reranking improves an
    answer, and must never be the reason there is none.
    """
    if mode not in RERANK_MODES:
        raise ValueError(f"mode must be one of {RERANK_MODES}, got {mode!r}")
    if len(detailed) <= 1:
        return list(detailed[:top_k])
    try:
        scores = reranker.score(query, [_passage_text(p) for p, _ in detailed])
        if len(scores) != len(detailed):
            raise ValueError("reranker returned the wrong number of scores")
    except Exception as exc:  # noqa: BLE001 - fall back to retrieval order
        logger.warning("reranking failed (%s); keeping retrieval order", type(exc).__name__)
        return list(detailed[:top_k])

    by_score = sorted(range(len(detailed)), key=lambda i: (-scores[i], i))
    position = {index: rank for rank, index in enumerate(by_score, start=1)}
    if mode == "blend":
        order = sorted(
            range(len(detailed)),
            key=lambda i: (-rrf_score([i + 1, position[i]], k=rrf_k), position[i]),
        )
    else:
        order = by_score

    result = []
    for rank, index in enumerate(order[:top_k], start=1):
        passage, detail = detailed[index]
        result.append(
            (
                RetrievedPassage(
                    segment=passage.segment,
                    score=passage.score,
                    rank=rank,
                    retrieval_method=passage.retrieval_method,
                ),
                {**detail, "rerank_score": scores[index], "retrieval_rank": index + 1},
            )
        )
    return result
