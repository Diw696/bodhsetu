"""Ask evaluation: does the evidence that answers a question reach the model?

    python -m evaluation.ask_eval --label baseline
    python -m evaluation.ask_eval --label baseline-bm25 --no-dense
    python -m evaluation.ask_eval --label x --split dev --show-failures

The corpus is frozen (``data/annotations/ask-eval/corpus.json`` pins every PDF
by SHA-256) and is processed in memory by the real extraction and segmentation
pipeline, so no database is touched and a user's uploads cannot move a score.

Gold evidence is a short *verbatim snippet*, not a clause id, because chunking
is one of the things being changed. Matching ignores everything but letters and
digits, so spacing defects from PDF extraction do not count against a system.

The headline number is ``answer_ready``: the sufficiency gate accepted the
question AND every gold evidence group is inside the context the model would be
given, after the character budget is applied. The budget is the same for every
configuration, so larger chunks cannot buy a better score for free.

By default this measures retrieval and the gate only, with no model call.

``--generate`` also scores what the configured model writes, on a fixed sample
(every unanswerable question and every third answerable one), paced to stay
inside a metered key. An answer counts as correct when it contains every gold
fact; a declined question counts when the gate or the model says the documents
do not answer it. Both checks are string checks, so they are a screen, not a
judgement of the whole answer: read the answers in the results file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import unicodedata
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
ANNOTATIONS = REPO_ROOT / "data" / "annotations" / "ask-eval"
CORPUS_DIR = REPO_ROOT / "data" / "eval_corpus" / "raw"
RESULTS_DIR = REPO_ROOT / "evaluation" / "ask-eval"


def squash(text: str) -> str:
    """Letters and digits only, lower-cased: the comparison key for evidence."""
    folded = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(ch for ch in folded if ch.isalnum() and ch.isascii())


def load_questions(path: Path = ANNOTATIONS / "questions.jsonl") -> List[Dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def groups_found(groups: Sequence[Sequence[str]], text_key: str) -> int:
    """How many evidence groups have at least one alternative in ``text_key``."""
    return sum(1 for group in groups if any(squash(alt) in text_key for alt in group))


def first_hit_rank(groups: Sequence[Sequence[str]], texts: Sequence[str]) -> Optional[int]:
    """1-based rank of the first passage holding any gold snippet."""
    wanted = [squash(alt) for group in groups for alt in group]
    for rank, text in enumerate(texts, start=1):
        key = squash(text)
        if any(w in key for w in wanted):
            return rank
    return None


# --------------------------------------------------------------------------- #
# Corpus
# --------------------------------------------------------------------------- #

def load_corpus():
    """Process the frozen PDFs with the real pipeline. Returns (segments, titles, meta)."""
    from backend.app.ask.corpus import _to_clause_segment
    from backend.app.document_processing.pdf_extractor import extract_pdf
    from backend.app.document_processing.schemas import SourceMetadata
    from backend.app.document_processing.segmentation_cli import (
        result_payload,
        segment_extraction,
    )
    from backend.app.document_processing.pdf_extractor import result_to_json

    manifest = json.loads((ANNOTATIONS / "corpus.json").read_text(encoding="utf-8"))
    segments, titles, doc_of_key = [], {}, {}
    ordinal_id = 0
    for number, entry in enumerate(manifest["documents"], start=1):
        path = CORPUS_DIR / entry["file"]
        if not path.exists():
            raise SystemExit(f"missing evaluation PDF: {path} (see corpus.json)")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != entry["sha256"]:
            raise SystemExit(f"checksum mismatch for {entry['file']}: the corpus is frozen")
        extraction = extract_pdf(
            path, source_metadata=SourceMetadata(title=entry["title"])
        )
        payload = json.loads(result_to_json(extraction))
        results, _ = segment_extraction(payload)
        document_id = f"DOC-{number:04d}"
        doc_of_key[entry["key"]] = document_id
        titles[document_id] = entry["title"]
        for record in result_payload(results["clause_aware"], payload)["segments"]:
            ordinal_id += 1
            # The pipeline's own field names; the database layer renames them
            # to these on the way out, so the same mapping is applied here.
            record = {
                **record,
                "clause_id": f"CLS-{ordinal_id:07d}",
                "pages": record["page_offsets"],
                "parent_clause_id": record.get("parent_segment_id"),
            }
            segment = _to_clause_segment(
                record, document_id, f"VER-{number:04d}", "clause_aware",
                document_title=entry["title"],
            )
            if segment is not None:
                segments.append(segment)
    return segments, titles, {"manifest": manifest, "doc_of_key": doc_of_key}


def validate_labels(questions, segments, doc_of_key) -> List[str]:
    """Every gold group must exist somewhere in its document's full text."""
    full: Dict[str, str] = defaultdict(str)
    for segment in sorted(segments, key=lambda s: (s.document_id, s.ordinal)):
        full[segment.document_id] += squash(segment.text)
    problems = []
    for item in questions:
        if not item["answerable"]:
            continue
        text = full[doc_of_key[item["doc"]]]
        for group in item["evidence"]:
            if not any(squash(alt) in text for alt in group):
                problems.append(f"{item['id']}: no alternative of {group} is in {item['doc']}")
    return problems


# --------------------------------------------------------------------------- #
# Run
# --------------------------------------------------------------------------- #

def answer_matches(groups: Sequence[Sequence[str]], answer: str) -> bool:
    """Every gold fact group has an alternative in the answer.

    Digit commas are ignored ("5,000" = "5000"). Short words such as "no" must
    match as whole words, or "know" would count.
    """
    def flat(text: str) -> str:
        folded = unicodedata.normalize("NFKC", text or "").lower()
        folded = re.sub(r"(?<=\d),(?=\d)", "", folded)
        return re.sub(r"[\u2010-\u2015]", "-", folded).replace("\u2019", "'")

    body = flat(answer)

    def has(alternative: str) -> bool:
        wanted = flat(alternative)
        if len(wanted) <= 4:
            return re.search(rf"(?<![a-z0-9]){re.escape(wanted)}(?![a-z0-9])", body) is not None
        return wanted in body

    return all(any(has(alt) for alt in group) for group in groups)


def generation_sample(questions):
    """All unanswerable questions plus every third answerable one."""
    answerable = [q for q in questions if q["answerable"]]
    return answerable[::3] + [q for q in questions if not q["answerable"]]


def summarise_generation(rows) -> Dict[str, Any]:
    scored = [r for r in rows if not r["provider_failed"]]
    answerable = [r for r in scored if r["answerable"]]
    unanswerable = [r for r in scored if not r["answerable"]]

    def share(items, test):
        return round(sum(1 for r in items if test(r)) / len(items), 4) if items else None

    return {
        "asked": len(rows),
        "not_scored_provider_failed": len(rows) - len(scored),
        "answerable": len(answerable),
        "unanswerable": len(unanswerable),
        "answerable_correct": share(answerable, lambda r: r["correct"]),
        "answerable_wrongly_declined": share(answerable, lambda r: r["declined"]),
        "answerable_answered_but_missing_fact": share(
            answerable, lambda r: not r["declined"] and not r["correct"]),
        "unanswerable_correctly_declined": share(unanswerable, lambda r: r["declined"]),
        "answers_with_figure_removed": sum(1 for r in scored if r["figures_removed"]),
        "answered_with_citation": share(
            [r for r in scored if not r["declined"]], lambda r: r["citations"] > 0),
    }


def build_pipeline(segments, titles, *, dense: bool, generate: bool = False,
                   rerank_mode: str = "off"):
    """The pipeline the application builds, minus the network and the model."""
    from backend.app.ask.service import AskService
    from rag_module.citation.verifier import CitationVerifier
    from rag_module.config.settings import Settings as RagSettings
    from rag_module.generation.generator import ExtractiveGenerator
    from rag_module.pipeline import AskPipeline
    from rag_module.retrieval.hybrid_retriever import HybridRetriever
    from backend.app.db.config import load_dotenv

    load_dotenv()
    settings = RagSettings.from_env()
    embedder = None
    if dense:
        embedder = AskService(repository=None, settings=settings)._load_embedder()
        if embedder is None:
            raise SystemExit("the embedding model could not be loaded; use --no-dense")
    from backend.app.ask.corpus import CorpusSnapshot
    from backend.app.ask.service import search_units

    units = search_units(
        CorpusSnapshot(segments=segments, document_titles=titles), settings
    )
    retriever = HybridRetriever(embedder=embedder, rrf_k=settings.rrf_k)
    retriever.index(units)
    if generate:
        from rag_module.generation.generator import GroundedGenerator
        from rag_module.generation.providers import resolve_provider

        provider = resolve_provider(settings)
        if provider is None:
            raise SystemExit("--generate needs a configured model (NIYAMSETU_RAG_LLM_PROVIDER)")
        generator = GroundedGenerator(
            provider,
            temperature=0.0,
            max_tokens=settings.llm_max_tokens,
            timeout_seconds=float(getattr(settings, "llm_timeout_seconds", 60.0)),
            context_char_budget=settings.context_char_budget,
            max_passage_chars=settings.max_passage_chars,
        )
    else:
        generator = ExtractiveGenerator(
            reason="evaluation",
            context_char_budget=settings.context_char_budget,
            max_passage_chars=settings.max_passage_chars,
        )
    reranker = None
    if rerank_mode != "off":
        from rag_module.reranking.cross_encoder import CrossEncoderReranker

        reranker = CrossEncoderReranker()
    pipeline = AskPipeline(
        retriever,
        reranker=reranker,
        rerank_mode=rerank_mode if reranker else "blend",
        generator=generator,
        verifier=CitationVerifier(),
        document_titles=titles,
        top_k=max(settings.retrieval_top_k, 6),
        candidate_depth=settings.candidate_depth,
        context_char_budget=settings.context_char_budget,
        max_passage_chars=settings.max_passage_chars,
        external=None,
    )
    return pipeline, settings, len(units)


def run_question(pipeline, settings, item) -> Dict[str, Any]:
    from rag_module.core.models import RAGQuery
    from rag_module.generation.context import build_context

    kwargs: Dict[str, Any] = {"question": item["question"], "top_k": 6, "use_external": False}
    # Conversation history is only sent once the query model can carry it, so
    # the same runner measures the system before and after chat memory exists.
    if item.get("history") and "history" in RAGQuery.__dataclass_fields__:
        kwargs["history"] = list(item["history"])

    started = time.perf_counter()
    response = pipeline.ask(RAGQuery(**kwargs))
    latency = (time.perf_counter() - started) * 1000.0

    passages = list(response.retrieved_passages)
    unique = [
        replace(p, segment=replace(p.segment, clause_id=f"{p.clause_id}~{i}"))
        for i, p in enumerate(passages)
    ]
    context = build_context(
        unique,
        budget_chars=settings.context_char_budget,
        max_passage_chars=settings.max_passage_chars,
    )
    context_key = "".join(squash(block.text) for block in context.blocks)
    groups = item["evidence"]
    found = groups_found(groups, context_key) if item["answerable"] else 0
    in_context = bool(item["answerable"]) and found == len(groups)
    metadata = response.metadata or {}
    status = str(metadata.get("status") or "")
    refused = bool((metadata.get("generation") or {}).get("refused"))
    declined = status in ("insufficient_evidence", "no_evidence") or refused
    return {
        "status": status,
        "declined": declined,
        "provider_failed": status in (
            "provider_unavailable", "generation_timeout",
            "invalid_model_response", "generation_failed"),
        "correct": bool(item["answerable"] and not declined
                        and answer_matches(item["answer"], response.answer)),
        "answer": response.answer,
        "citations": len(response.citations),
        "figures_removed": (metadata.get("figure_check") or {}).get("removed_sentences") or [],
        "id": item["id"],
        "split": item["split"],
        "category": item["category"],
        "question": item["question"],
        "answerable": item["answerable"],
        "accepted": bool(response.sufficient_evidence),
        "evidence_in_context": in_context,
        "answer_ready": bool(item["answerable"] and response.sufficient_evidence and in_context),
        "first_hit_rank": first_hit_rank(groups, [p.segment.text for p in passages])
        if item["answerable"] else None,
        "passage_chars": [len(p.segment.text) for p in passages],
        "top_rerank_score": max(
            (d["rerank_score"] for d in (metadata.get("fusion") or {}).values()
             if "rerank_score" in d), default=None),
        "latency_ms": round(latency, 1),
    }


def summarise(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    answerable = [r for r in rows if r["answerable"]]
    unanswerable = [r for r in rows if not r["answerable"]]

    def share(items, key):
        return round(sum(1 for r in items if r[key]) / len(items), 4) if items else None

    return {
        "questions": len(rows),
        "answerable": len(answerable),
        "unanswerable": len(unanswerable),
        "answer_ready": share(answerable, "answer_ready"),
        "evidence_in_context": share(answerable, "evidence_in_context"),
        "gate_accepts_answerable": share(answerable, "accepted"),
        "gate_refuses_unanswerable": (
            round(1 - share(unanswerable, "accepted"), 4) if unanswerable else None
        ),
        "mrr": round(
            sum(1 / r["first_hit_rank"] for r in answerable if r["first_hit_rank"])
            / len(answerable), 4
        ) if answerable else None,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--label", required=True, help="name of this run, used for the results file")
    parser.add_argument("--split", choices=("all", "dev", "heldout"), default="all")
    parser.add_argument("--rerank", choices=("off", "blend", "replace"), default="replace",
                        help="reorder candidates with the cross-encoder")
    parser.add_argument("--no-dense", action="store_true", help="BM25 only (the warm-up state)")
    parser.add_argument("--generate", action="store_true",
                        help="also score the configured model's answers on a fixed sample")
    parser.add_argument("--ids", help="comma-separated question ids to run instead of a split or sample")
    parser.add_argument("--pause", type=float, default=22.0,
                        help="seconds between model calls, for a metered key")
    parser.add_argument("--show-failures", action="store_true",
                        help="print failing DEV questions only; held-out ones stay unread")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    segments, titles, meta = load_corpus()
    questions = load_questions()
    problems = validate_labels(questions, segments, meta["doc_of_key"])
    if problems:
        print("LABEL ERRORS - fix the annotations before scoring:")
        print("\n".join(problems))
        return 1
    if args.split != "all":
        questions = [q for q in questions if q["split"] == args.split]

    started = time.perf_counter()
    pipeline, settings, unit_count = build_pipeline(
        segments, titles, dense=not args.no_dense, generate=args.generate,
        rerank_mode=args.rerank
    )
    index_seconds = time.perf_counter() - started

    if args.ids:
        wanted = set(args.ids.split(","))
        questions = [q for q in questions if q["id"] in wanted]
    elif args.generate:
        questions = generation_sample(questions)
    rows = []
    for item in questions:
        row = run_question(pipeline, settings, item)
        rows.append(row)
        if args.generate:
            called_model = row["status"] not in ("insufficient_evidence", "no_evidence")
            print(f"  {row['id']} {row['status']:22s} declined={row['declined']} "
                  f"correct={row['correct']}", flush=True)
            if called_model and item is not questions[-1]:
                time.sleep(args.pause)
    report = {
        "label": args.label,
        "config": {
            "dense": not args.no_dense,
            "rerank": args.rerank,
            "segments": len(segments),
            "search_units": unit_count,
            "documents": len(titles),
            "context_char_budget": settings.context_char_budget,
            "max_passage_chars": settings.max_passage_chars,
            "embedding_model": settings.embedding_model_name if not args.no_dense else None,
            "index_seconds": round(index_seconds, 1),
        },
        "generation": summarise_generation(rows) if args.generate else None,
        "overall": summarise(rows),
        "by_split": {
            split: summarise([r for r in rows if r["split"] == split])
            for split in ("dev", "heldout") if any(r["split"] == split for r in rows)
        },
        "by_category": {
            category: summarise([r for r in rows if r["category"] == category])
            for category in sorted({r["category"] for r in rows})
        },
        "rows": rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"{args.label}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"\n{args.label}: {len(segments)} segments -> {unit_count} search units, index {index_seconds:.0f}s")
    for name, block in [("overall", report["overall"]), *report["by_split"].items()]:
        print(f"  {name:8s} " + "  ".join(f"{k}={v}" for k, v in block.items() if k != "questions"))
    print("  by category (answer_ready, or refusal rate for unanswerable):")
    for category, block in report["by_category"].items():
        value = block["answer_ready"] if block["answerable"] else block["gate_refuses_unanswerable"]
        print(f"    {category:13s} {value}  (n={block['questions']})")
    if args.show_failures:
        print("  failing dev questions:")
        for r in rows:
            bad = (not r["answer_ready"]) if r["answerable"] else r["accepted"]
            if bad and r["split"] == "dev":
                print(f"    {r['id']} {r['category']:12s} accepted={r['accepted']!s:5s} "
                      f"in_context={r['evidence_in_context']!s:5s} rank={r['first_hit_rank']} {r['question']}")
    if args.generate:
        print("  model answers:")
        for key, value in report["generation"].items():
            print(f"    {key} = {value}")
    print(f"  written to {out.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
