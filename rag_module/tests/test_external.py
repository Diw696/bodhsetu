"""External discovery: allowlist, audience matching, provenance, no network."""

from __future__ import annotations

from urllib.parse import urlparse

import pytest

from rag_module.external import (
    ALLOWED_HOSTS,
    OFFICIAL_SOURCES,
    ExternalDiscovery,
    is_allowed_url,
)
from rag_module.external.discovery import chunk_page
from rag_module.external.fetch import ExternalFetchError, FetchedDocument, get_json

FARMER = {"primary_occupation": "Farmer", "state": "Punjab", "age_group": "26-40"}
STUDENT = {"primary_occupation": "Student"}
INTENT = "what are the best policies for me to improve my income or get government help?"

PAGE = (
    "Under the scheme, all land holding farmer families are eligible for income "
    "support of Rs. 6000 per year, payable in three equal instalments directly "
    "into the bank accounts of beneficiaries. " * 3
)


def fake_pdf(url: str) -> FetchedDocument:
    return FetchedDocument(url=url, pages=["cover page", PAGE], fetched_at="2026-11-18T10:00:00+00:00")


def discovery(**kw) -> ExternalDiscovery:
    return ExternalDiscovery(fetch_pdf=fake_pdf, fetch_json=lambda url: {"pages": []}, **kw)


# --------------------------------------------------------------- allowlist


def test_every_registered_source_is_on_the_allowlist():
    for source in OFFICIAL_SOURCES:
        assert is_allowed_url(str(source["url"])), source["id"]
        assert source["as_of"] and source["publisher"] and source["audiences"]
        assert source["summary"] and source["short"]


@pytest.mark.parametrize(
    "url",
    [
        "http://fw.pmkisan.gov.in/x.pdf",          # not https
        "https://evil.example.com/x.pdf",
        "https://fw.pmkisan.gov.in.evil.com/x",    # look-alike host
        "file:///etc/passwd",
        "https://localhost/admin",
        "https://169.254.169.254/latest/meta-data",
    ],
)
def test_urls_outside_the_allowlist_are_refused(url):
    assert not is_allowed_url(url)
    with pytest.raises(ExternalFetchError):
        get_json(url)


def test_allowlist_hosts_are_exact_names():
    assert all("*" not in h and "/" not in h for h in ALLOWED_HOSTS)


# ---------------------------------------------------------------- chunking


def test_chunks_are_exact_substrings_with_true_offsets():
    text = ("Eligible farmers receive support. " * 80).strip()
    spans = chunk_page(text)
    assert len(spans) > 1
    for start, end in spans:
        assert text[start:end] == text[start:end].strip()
        assert end - start >= 120


# --------------------------------------------------------------- discovery


def test_pure_intent_farmer_gets_official_passages_with_provenance():
    result = discovery().discover(INTENT, FARMER)
    assert result.passages and result.has_official
    seg = result.passages[0].segment
    assert seg.metadata["source_kind"] == "external"
    assert seg.metadata["authority"] == "official"
    assert seg.metadata["source_url"].startswith("https://")
    assert seg.metadata["as_of"] and seg.metadata["accessed_at"] == "2026-11-18T10:00:00+00:00"
    assert seg.page_start == 2 and seg.pages[0].page_number == 2
    # offsets are real offsets into the page text that was read
    assert PAGE[seg.pages[0].char_start : seg.pages[0].char_end] == seg.text


def test_student_is_offered_student_schemes_not_farmer_ones():
    picked = {str(s["id"]) for s in discovery()._pick_sources(INTENT, STUDENT)}
    assert picked and "pm-kisan-guidelines" not in picked
    assert picked <= {"pm-usp-csss-guidelines", "pib-pm-internship", "pib-pmjdy"}


@pytest.mark.parametrize(
    "occupation",
    [
        "Student", "Farmer (कृषक)", "Salaried employee", "Daily-wage worker (दैनिक वेतनभोगी)",
        "Self-employed / Business owner", "Homemaker", "Job seeker", "Retired", "Other",
    ],
)
def test_every_dropdown_occupation_has_an_official_source(occupation):
    assert discovery()._pick_sources(INTENT, {"primary_occupation": occupation})


def test_a_generic_word_never_borrows_another_occupations_scheme():
    # "loan" is generic: a student asking about a loan has not asked for KCC
    assert discovery()._pick_sources("what loan can I get", STUDENT) == []


def test_a_schemes_own_word_works_for_anyone():
    picked = [s["id"] for s in discovery()._pick_sources("how can i get governemnt internship", FARMER)]
    assert picked == ["pib-pm-internship"]


def test_naming_a_topic_overrides_the_audience_filter():
    # two distinctive words match the PM-KISAN tags: the user asked for it
    assert discovery().covers("explain PM Kisan samman nidhi eligibility", STUDENT)


def test_off_topic_question_without_a_profile_goes_nowhere():
    result = discovery().discover("What is the capital of Portugal?", {})
    assert result.passages == []


def test_a_failing_source_is_a_note_not_an_exception():
    def broken(url):
        raise ExternalFetchError("could not reach the source (ConnectError)")

    result = ExternalDiscovery(fetch_pdf=broken, fetch_json=lambda u: {}).discover(INTENT, FARMER)
    assert result.passages == []
    assert any("could not reach" in n for n in result.notes)


def test_only_topic_words_leave_the_server():
    sent = []

    def spy(url):
        sent.append(url)
        return {"query": {"search": [], "pages": []}}

    ExternalDiscovery(
        fetch_pdf=fake_pdf, fetch_json=spy, wikipedia_without_contact=True
    ).discover(INTENT, {**FARMER, "annual_income": "Below 1 lakh", "district": "Ludhiana"})
    joined = " ".join(sent).lower()
    assert sent and "kisan" in joined          # the occupation's curated topics
    for private in ("punjab", "ludhiana", "26-40", "lakh"):
        assert private not in joined


def test_wikipedia_is_background_and_needs_a_contact(monkeypatch):
    extract = "PM-KISAN is an initiative by the government of India that gives income support. " * 3

    def fake_json(url):
        if "list=search" in url:
            return {"query": {"search": [{"pageid": 101, "title": "Pradhan Mantri Kisan Samman Nidhi"}]}}
        return {"query": {"pages": [{
            "pageid": 101, "title": "Pradhan Mantri Kisan Samman Nidhi", "extract": extract,
            "fullurl": "https://en.wikipedia.org/wiki/Pradhan_Mantri_Kisan_Samman_Nidhi",
            "touched": "2026-05-01T00:00:00Z",
        }]}}

    monkeypatch.delenv("NIYAMSETU_EXTERNAL_CONTACT", raising=False)
    off = ExternalDiscovery(fetch_pdf=fake_pdf, fetch_json=fake_json).discover(INTENT, FARMER)
    assert any("NIYAMSETU_EXTERNAL_CONTACT" in n for n in off.notes)
    assert not any(p.segment.metadata["authority"] == "background" for p in off.passages)

    monkeypatch.setenv("NIYAMSETU_EXTERNAL_CONTACT", "https://example.org/contact")
    on = ExternalDiscovery(fetch_pdf=fake_pdf, fetch_json=fake_json).discover(INTENT, FARMER)
    background = [p for p in on.passages if p.segment.metadata["authority"] == "background"]
    assert background and background[0].segment.metadata["as_of"] == "article as of 2026-05-01"
    assert background[0].segment.metadata["source_url"].startswith("https://en.wikipedia.org/wiki/")
    # official evidence always ranks ahead of background
    ranks = [p.segment.metadata["authority"] for p in on.passages]
    assert ranks.index("official") < ranks.index("background")


def test_a_student_with_nothing_official_still_gets_background(monkeypatch):
    """A question no official source covers, from a student: Wikipedia only."""
    monkeypatch.setenv("NIYAMSETU_EXTERNAL_CONTACT", "https://example.org/contact")
    text = "The National Scholarship Portal is a one-stop platform for scholarships in India. " * 3

    def fake_json(url):
        if "list=search" in url:
            return {"query": {"search": [{"pageid": 7, "title": "National Scholarship Portal"}]}}
        return {"query": {"pages": [{"pageid": 7, "title": "National Scholarship Portal",
                                     "extract": text, "fullurl": "https://en.wikipedia.org/wiki/NSP"}]}}

    d = ExternalDiscovery(fetch_pdf=fake_pdf, fetch_json=fake_json, sources=[])
    result = d.discover("which scholarships are there for me?", STUDENT)
    assert result.passages
    assert all(p.segment.metadata["authority"] == "background" for p in result.passages)
