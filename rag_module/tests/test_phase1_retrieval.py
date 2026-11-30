"""Chunking, chat memory, query tidying, the figure check and the vector cache."""

from __future__ import annotations

import pytest

from rag_module.chunking import MAX_CHARS, build_chunks, is_chunk, public_segment
from rag_module.citation.grounding import check_figures, figures_in
from rag_module.citation.verifier import CitationVerifier
from rag_module.core.models import ClauseSegment, PageProvenance, RetrievedPassage
from rag_module.embeddings.cache import CachingEmbedder
from rag_module.embeddings.mock import MockEmbedder
from rag_module.followup import contextualize, is_follow_up
from rag_module.query_normalize import normalize_query
from rag_module.reranking.cross_encoder import CrossEncoderReranker, rerank


def clause(n, text, *, doc="DOC-0001", page=1, level=1, heading=None, number=None):
    return ClauseSegment(
        document_id=doc,
        version_id="VER-" + doc[-4:],
        clause_id=f"CLS-{n:07d}",
        fingerprint=f"fp{n}",
        ordinal=n,
        segment_type="clause",
        text=text,
        page_start=page,
        page_end=page,
        pages=[PageProvenance(page, 0, len(text), 0, 1)],
        level=level,
        heading=heading,
        clause_number=number,
    )


# ------------------------------------------------------------------ chunking

def test_small_clauses_are_merged_and_each_stays_resolvable():
    clauses = [clause(i, f"Row {i}: the district is served by bank number {i}.") for i in range(1, 21)]
    chunks = build_chunks(clauses, {"DOC-0001": "Lead Bank Scheme"})
    assert len(chunks) < len(clauses)
    members = [m["clause_id"] for c in chunks for m in c.metadata["members"]]
    assert members == [c.clause_id for c in clauses]
    assert chunks[0].metadata["search_prefix"].startswith("Lead Bank Scheme")


def test_a_huge_clause_is_split_without_losing_text():
    text = " ".join(f"Sentence number {i} states a condition." for i in range(600))
    chunks = build_chunks([clause(1, text)])
    assert len(chunks) > 1
    assert all(len(c.text) <= MAX_CHARS for c in chunks)
    assert len({c.clause_id for c in chunks}) == len(chunks), "internal ids must be unique"
    joined = " ".join(c.text for c in chunks)
    assert all(f"Sentence number {i} states" in joined for i in range(600))
    for chunk in chunks:
        for member in chunk.metadata["members"]:
            assert member["text"] in text, "a member must be verbatim in its clause"


def test_chunks_never_cross_documents():
    chunks = build_chunks([clause(1, "Alpha rule."), clause(2, "Beta rule.", doc="DOC-0002")])
    assert [c.document_id for c in chunks] == ["DOC-0001", "DOC-0002"]


def test_public_segment_carries_a_real_clause_id():
    chunk = build_chunks([clause(1, "First rule.", number="1"), clause(2, "Second rule.", number="2")])[0]
    shown = public_segment(chunk, "CLS-0000002")
    assert shown.clause_id == "CLS-0000002" and shown.clause_number == "2"
    assert "#" not in shown.clause_id and not is_chunk(shown)


# ----------------------------------------------------------------- citations

def test_a_citation_names_the_member_that_supports_the_sentence():
    clauses = [
        clause(1, "The scheme is run by the Ministry of Education.", page=1),
        clause(2, "Parental income up to Rs. 4.5 lakh per annum is eligible.", page=2),
        clause(3, "Payments go to the bank account of the student.", page=3),
    ]
    chunk = build_chunks(clauses)[0]
    passage = RetrievedPassage(segment=chunk, score=1.0, rank=1, retrieval_method="hybrid")
    report = CitationVerifier().build_citations(
        "The family income limit is Rs 4.5 lakh per annum [S1].", {"S1": passage}
    )
    (citation,) = report.citations
    assert citation.clause_id == "CLS-0000002"
    assert (citation.page_start, citation.page_end) == (2, 2)
    assert citation.quote in clauses[1].text
    assert citation.verification_status == "STRICT_VERBATIM"
    assert citation.marker == "S1"
    assert report.resolved_clause_ids == {chunk.clause_id: "CLS-0000002"}


def test_a_long_member_is_quoted_where_it_supports_the_claim():
    filler = " ".join("General background text about the programme." for _ in range(20))
    text = filler + " Interns receive a monthly stipend of 5000 rupees. " + filler
    chunk = build_chunks([clause(1, text[:MAX_CHARS - 10])])[0]
    passage = RetrievedPassage(segment=chunk, score=1.0, rank=1, retrieval_method="hybrid")
    report = CitationVerifier().build_citations(
        "The monthly stipend is 5000 rupees [S1].", {"S1": passage}
    )
    quote = report.citations[0].quote
    assert "stipend of 5000" in quote and quote in text


# --------------------------------------------------------------- chat memory

@pytest.mark.parametrize("question", [
    "What about its age limit?", "And how much does it pay?", "Who cannot get it?",
    "How do I renew?",
])
def test_follow_ups_carry_the_earlier_subject(question):
    history = ["Tell me about the PM Internship Scheme."]
    assert is_follow_up(question)
    assert contextualize(question, history).startswith(history[0])


@pytest.mark.parametrize("question", [
    "What is the family income limit for the PM-USP scholarship?",
    "How often should fire drills be held on campus?",
])
def test_standalone_questions_ignore_history(question):
    assert contextualize(question, ["Tell me about Jan Dhan accounts."]) == question


def test_a_chain_of_follow_ups_keeps_the_original_subject():
    history = ["Tell me about the PM Internship Scheme.", "What about its age limit?"]
    resolved = contextualize("And how much does it pay?", history)
    assert "PM Internship Scheme" in resolved and resolved.endswith("pay?")


def test_no_history_changes_nothing():
    assert contextualize("What about its age limit?", []) == "What about its age limit?"


# ------------------------------------------------------------ query tidying

VOCAB = {"income", "limit", "scholarship", "government", "internship", "whether", "safety"}


def test_spelling_is_corrected_only_towards_corpus_words():
    result = normalize_query("what is the incom limit for scholorship", VOCAB)
    assert result.text == "what is the income limit for scholarship"
    assert "incom" in result.search_text, "the user's own words stay in the search"


def test_a_real_word_that_is_merely_similar_is_left_alone():
    assert not normalize_query("what is the weather today", VOCAB).changed


def test_hinglish_is_translated():
    result = normalize_query("scholarship ke liye income kitni honi chahiye?", VOCAB)
    assert result.hinglish and "how much" in result.text and "liye" not in result.text


def test_english_containing_me_and_to_is_not_hinglish():
    assert not normalize_query("tell me how to apply for the internship", VOCAB).hinglish


# ------------------------------------------------------------- figure check

SOURCE = "Interns receive Rs 5,000 a month, of which 4,500 is from the government, for fifteen days."


def test_supported_figures_pass_unchanged():
    answer = "The stipend is ₹5000 [S1]. The government pays 4,500 [S1] for 15 days."
    assert check_figures(answer, [SOURCE]).answer == answer


def test_an_invented_figure_removes_only_its_sentence():
    report = check_figures("The stipend is 5,000 [S1]. That is 60,000 a year [S1].", [SOURCE])
    assert report.answer == "The stipend is 5,000 [S1]."
    assert report.unsupported == ["60000"]


def test_markers_and_list_numbering_are_not_claims():
    answer = "1. Register on the portal [S3].\n2. Complete the profile [S4]."
    assert check_figures(answer, ["Register on the portal."]).clean


def test_a_figure_from_the_question_is_allowed():
    assert check_figures("Yes, 3 lakh is within the limit.", ["limit of 4.5 lakh", "I earn 3 lakh"]).clean


def test_numbers_broken_by_pdf_extraction_still_count():
    assert "457" in {*figures_in("457")}
    assert check_figures("457 banks are onboarded.", ["a total of 45\n7 banks"]).clean


def test_a_dotted_date_in_the_source_supports_the_written_date():
    source = "exempted from the requirement till 31.3.2020; cut-off 01.02.2019."
    answer = "They are exempt until 31 March 2020, and the cut-off is 1 February 2019."
    assert check_figures(answer, [source]).clean


def test_a_wrong_day_in_a_date_is_still_caught():
    report = check_figures("They are exempt until 30 March 2020.", ["till 31.3.2020"])
    assert report.unsupported == ["30"]


# ------------------------------------------------------------------ rerank

class KeywordModel:
    """Stands in for the cross-encoder: scores by the presence of a word."""

    def predict(self, pairs, **_):
        return [5.0 if "stipend" in text else -5.0 for _, text in pairs]


def pool():
    texts = ["Fire drills each semester.", "Hostel rules.", "The monthly stipend is 5000."]
    return [
        (RetrievedPassage(segment=clause(i, t), score=1.0 / i, rank=i, retrieval_method="hybrid"), {})
        for i, t in enumerate(texts, 1)
    ]


def test_rerank_replace_moves_the_relevant_passage_first():
    result = rerank(CrossEncoderReranker(model=KeywordModel()), "stipend?", pool(), top_k=2, mode="replace")
    assert [p.clause_id for p, _ in result] == ["CLS-0000003", "CLS-0000001"]
    assert [p.rank for p, _ in result] == [1, 2]
    assert result[0][1]["retrieval_rank"] == 3


def test_a_failing_reranker_keeps_retrieval_order():
    class Broken:
        def score(self, *_):
            raise RuntimeError("model fell over")

    result = rerank(Broken(), "stipend?", pool(), top_k=2, mode="replace")
    assert [p.clause_id for p, _ in result] == ["CLS-0000001", "CLS-0000002"]


def test_an_unknown_mode_is_rejected():
    with pytest.raises(ValueError):
        rerank(CrossEncoderReranker(model=KeywordModel()), "q", pool(), top_k=2, mode="magic")


# ------------------------------------------------------------- vector cache

class CountingEmbedder(MockEmbedder):
    calls = 0

    def embed_texts(self, texts):
        type(self).calls += len(texts)
        return super().embed_texts(texts)


def test_passage_vectors_are_computed_once(tmp_path):
    CountingEmbedder.calls = 0
    inner = CountingEmbedder()
    first = CachingEmbedder(inner, tmp_path / "v.sqlite", model_id="m")
    vectors = first.embed_texts(["alpha", "beta"])
    again = CachingEmbedder(inner, tmp_path / "v.sqlite", model_id="m")
    assert again.embed_texts(["beta", "alpha"]) == [vectors[1], vectors[0]]
    assert CountingEmbedder.calls == 2 and again.hits == 2


def test_another_model_does_not_reuse_vectors(tmp_path):
    CountingEmbedder.calls = 0
    inner = CountingEmbedder()
    CachingEmbedder(inner, tmp_path / "v.sqlite", model_id="a").embed_texts(["alpha"])
    CachingEmbedder(inner, tmp_path / "v.sqlite", model_id="b").embed_texts(["alpha"])
    assert CountingEmbedder.calls == 2
