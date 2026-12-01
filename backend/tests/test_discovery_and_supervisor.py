"""Policy Discovery, the Supervisor audit trail, evidence checks and the model fallback.

No test here reaches the internet: search and fetch are injected, and the
autouse fixture in conftest blanks the real keys.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import httpx
import pytest

from backend.app.discovery import official
from backend.app.discovery.metadata import read_pdf_facts
from backend.app.discovery.official import FetchRefused, domain_authority, is_official_url, safe_fetch
from backend.app.discovery.search import (GOVERNMENT_DOMAINS, RateLimited, SearchHit, TavilySearch, official_only,
                                          rate_limit, search_registry)
from backend.tests.pdf_builder import build_pdf_bytes

GUIDELINE_PDF = build_pdf_bytes([[
    "Government of India",
    "Ministry of Agriculture & Farmers Welfare",
    "F. No. 1-1/2019-Credit-I dated 21.06.2019",
    "Operational Guidelines for the Income Support Scheme for Farmers",
    "1. All landholding farmer families shall be eligible for the benefit.",
    "2. The benefit shall be paid in three equal instalments every year.",
], ["3. States shall identify beneficiaries.", "4. Institutional land holders are excluded."]])


# --------------------------------------------------------------------------- #
# A. Which URLs are official, and the guarded fetcher
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("url, ok", [
    ("https://pmkisan.gov.in/Documents/guidelines.pdf", True),
    ("https://fw.pmkisan.gov.in/x.pdf", True),
    ("https://egazette.nic.in/WriteReadData/2024/1.pdf", True),
    ("https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=1", True),
    ("http://pmkisan.gov.in/x.pdf", False),                     # not https
    ("https://pmkisan.gov.in.evil.example/x.pdf", False),       # look-alike suffix
    ("https://evilgov.in/x.pdf", False),                        # not a subdomain of gov.in
    ("https://user:pw@pmkisan.gov.in/x.pdf", False),            # credentials in URL
    ("https://pmkisan.gov.in:8443/x.pdf", False),               # non-default port
    ("https://example.com/pm-kisan.pdf", False),
    ("ftp://pmkisan.gov.in/x.pdf", False),
])
def test_only_https_government_hosts_are_official(url, ok):
    assert is_official_url(url) is ok


def test_domain_authority_names_the_site_owner_only_for_known_domains():
    assert domain_authority("www.rbi.org.in") == "Reserve Bank of India"
    assert domain_authority("fw.pmkisan.gov.in").startswith("Ministry of Agriculture")
    assert domain_authority("unknown.gov.in") is None


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def test_safe_fetch_refuses_a_redirect_off_the_official_list():
    def handler(request):
        return httpx.Response(302, headers={"location": "https://attacker.example/steal"})
    with pytest.raises(FetchRefused, match="official government sites"):
        safe_fetch("https://pmkisan.gov.in/a.pdf", client=_client(handler), resolve=lambda h: None)


def test_safe_fetch_follows_an_official_redirect_and_returns_the_final_url():
    def handler(request):
        if request.url.path == "/old.pdf":
            return httpx.Response(301, headers={"location": "/new.pdf"})
        return httpx.Response(200, content=GUIDELINE_PDF, headers={"content-type": "application/pdf"})
    final, body, ctype = safe_fetch("https://pmkisan.gov.in/old.pdf", client=_client(handler), resolve=lambda h: None)
    assert final.endswith("/new.pdf") and body.startswith(b"%PDF") and ctype == "application/pdf"


def test_safe_fetch_refuses_private_addresses_and_oversized_files(monkeypatch):
    def private(host):
        raise FetchRefused("the address points inside a private network, so it was not contacted")
    with pytest.raises(FetchRefused, match="private network"):
        safe_fetch("https://intranet.gov.in/a.pdf", client=_client(lambda r: httpx.Response(200)), resolve=private)

    monkeypatch.setattr(official, "MAX_BYTES", 100)
    big = _client(lambda r: httpx.Response(200, content=b"%PDF" + b"x" * 500))
    with pytest.raises(FetchRefused, match="larger than"):
        safe_fetch("https://pmkisan.gov.in/a.pdf", client=big, resolve=lambda h: None)


def test_the_real_resolver_rejects_loopback(monkeypatch):
    monkeypatch.setattr(official.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 443))])
    with pytest.raises(FetchRefused, match="private network"):
        official._public_addresses_only("pmkisan.gov.in")


# --------------------------------------------------------------------------- #
# B. Metadata comes from the document, never invented
# --------------------------------------------------------------------------- #

def test_metadata_is_read_from_the_document_text():
    facts = read_pdf_facts(GUIDELINE_PDF)
    assert facts.page_count == 2 and facts.text_chars > 100
    assert facts.publication_date.isoformat() == "2019-06-21" and facts.basis["publication_date"] == "document_text"
    assert facts.authority.startswith("Ministry of Agriculture")
    assert facts.reference_no and "2019" in facts.reference_no
    assert facts.document_type == "guideline"


def test_a_date_that_is_not_introduced_as_the_documents_own_is_not_its_publication_date():
    pdf = build_pdf_bytes([["Scheme notice for farmers in the state", "Applications close on 31.03.2020",
                            "Eligible farmers may apply at the block office"]])
    assert read_pdf_facts(pdf).publication_date is None


def test_a_scanned_pdf_has_no_text_to_verify():
    assert read_pdf_facts(build_pdf_bytes([[]])).text_chars == 0


# --------------------------------------------------------------------------- #
# C. Search providers
# --------------------------------------------------------------------------- #

def test_the_curated_registry_answers_pm_kisan():
    hits = search_registry("PM-KISAN latest guidelines")
    assert hits and hits[0].registry["id"] == "pm-kisan-guidelines" and hits[0].found_via == "registry"
    assert search_registry("latest guidelines") == []          # only generic words: nothing claimed


def test_tavily_is_restricted_to_government_domains_and_sends_only_the_query():
    seen = {}

    def handler(request):
        seen["body"] = request.read().decode()
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"results": [
            {"url": "https://pmkisan.gov.in/a.pdf", "title": "PM-KISAN guidelines", "content": "text", "score": .9},
            {"url": "https://news.example.com/pm-kisan", "title": "News", "content": "", "score": .8}]})
    hits = TavilySearch("k-test", client=httpx.Client(transport=httpx.MockTransport(handler))).search("PM-KISAN")
    import json
    body = json.loads(seen["body"])
    assert body["include_domains"] == GOVERNMENT_DOMAINS and body["query"] == "PM-KISAN"
    assert set(body) == {"query", "search_depth", "max_results", "include_domains", "include_answer"}
    assert seen["auth"] == "Bearer k-test"
    kept, rejected = official_only(hits)
    assert [h.url for h in kept] == ["https://pmkisan.gov.in/a.pdf"] and rejected == 1


def test_a_rejected_key_is_reported_not_crashed():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(RuntimeError, match="rejected the API key"):
        TavilySearch("bad", client=client).search("x y z")


def test_searches_are_rate_limited_per_account():
    key = "acct_test_" + uuid.uuid4().hex
    for i in range(3):
        rate_limit(key, now=1000.0 + i, limit=3)
    with pytest.raises(RateLimited):
        rate_limit(key, now=1004.0, limit=3)
    rate_limit(key, now=2000.0, limit=3)                       # the window has passed


# --------------------------------------------------------------------------- #
# D. Supervisor audit: no personal data
# --------------------------------------------------------------------------- #

def test_account_reference_is_stable_and_does_not_contain_the_contact():
    from backend.app.supervisor.audit import account_ref

    ref = account_ref("Rohit@Example.test")
    assert ref == account_ref("rohit@example.test") and ref.startswith("acct_")
    assert "rohit" not in ref and account_ref("") is None


def test_agent_trace_steps_lose_their_free_text_detail():
    from backend.app.supervisor.audit import steps_from_agent_trace

    steps = steps_from_agent_trace([{"step": "understand", "agent": "Intent", "status": "done", "ms": 2.5,
                                     "detail": "farmer in Rajasthan asking about income 90000", "label": "x"}])
    dumped = steps[0].model_dump()
    assert "detail" not in dumped and "Rajasthan" not in str(dumped)


def test_unknown_events_are_refused_and_detail_is_filtered(monkeypatch):
    from backend.app.supervisor import audit

    with pytest.raises(ValueError):
        audit.record_event("password_typed", "a@x.test", None)
    captured = {}

    class Conn:
        def execute(self, statement, params=None):
            if params and "d" in params:
                captured.update(params)
            return SimpleNamespace(scalar=lambda: "app_events")

    from contextlib import contextmanager

    @contextmanager
    def fake_transaction(url=None):
        yield Conn()

    monkeypatch.setattr("backend.app.db.engine.transaction", fake_transaction)
    assert audit.record_event("profile_updated", "a@x.test", None, reason="state", value="Rajasthan", token="t")
    assert captured["d"] == '{"reason": "state"}' and "a@x.test" not in str(captured)


def test_admin_view_is_hidden_from_everyone_else(monkeypatch):
    from fastapi.testclient import TestClient

    from backend.app.api.main import create_app
    from backend.app.supervisor.audit import is_admin

    monkeypatch.setenv("NIYAMSETU_ADMIN_CONTACTS", "admin@x.test")
    assert is_admin("ADMIN@x.test") and not is_admin("other@x.test") and not is_admin("")
    client = TestClient(create_app())
    assert client.get("/api/admin/supervisor").status_code == 404
    assert client.get("/api/admin/whoami").json() == {"admin": False}


# --------------------------------------------------------------------------- #
# E. Evidence checks
# --------------------------------------------------------------------------- #

def test_claim_level_checks_separate_location_quote_and_support():
    from backend.app.ask.evidence import claim_sentence, claim_support, enrich_citations

    answer = ("Landholding farmer families get the benefit in three instalments [S1]. "
              "The scheme also funds tractors for every village [S2].")
    clause = "All landholding farmer families shall be eligible. The benefit shall be paid in three equal instalments."
    assert claim_sentence(answer, "S1").startswith("Landholding farmer families")
    assert claim_support(claim_sentence(answer, "S1"), clause) == "supported"
    assert claim_support(claim_sentence(answer, "S2"), clause) == "weak"
    cites = [{"clause_id": "CLS-1", "version_id": "VER-1", "marker": "S1", "page_start": 3, "page_end": 3,
              "page_number": 3, "quote": "three equal instalments", "verification_status": "STRICT_VERBATIM"},
             {"clause_id": "CLS-1", "version_id": "VER-1", "marker": "S2", "page_start": 3, "page_end": 3,
              "page_number": 9, "quote": "three equal instalments", "verification_status": "AUDITED_SPAN_MATCH"}]
    enrich_citations(cites, answer, {"CLS-1": clause}, "postgresql://invalid-host-for-test/none", {"CLS-1": [3, 3]})
    assert cites[0]["evidence_id"] == "EV-CLS-1"
    assert cites[0]["checks"] == {"source_exists": "unknown", "location_verified": "yes", "quote_verified": "verbatim",
                                  "claim_supported": "supported"}
    assert cites[1]["checks"]["location_verified"] == "no" and cites[1]["checks"]["claim_supported"] == "weak"
    assert cites[1]["checks"]["quote_verified"] == "normalised"
    # Markers placed after the full stop still belong to the sentence before them.
    trailing = "NRIs are excluded. All other exclusions apply to state processes. [S1][S2]"
    assert claim_sentence(trailing, "S2") == "All other exclusions apply to state processes."
    assert claim_sentence("Farmers receive support 【S3】.", "S3").startswith("Farmers receive support")


# --------------------------------------------------------------------------- #
# F. Model fallback
# --------------------------------------------------------------------------- #

def test_the_fallback_model_is_used_only_when_the_primary_fails(monkeypatch):
    from rag_module.generation.providers import (FallbackProvider, InvalidModelResponse, MockProvider,
                                                 ProviderUnavailable, with_fallback)

    good = MockProvider(reply="from the fallback")
    down = FallbackProvider(MockProvider(fail_with=ProviderUnavailable("HTTP 429")), good)
    assert down.complete("s", "u").text == "from the fallback" and down.last_failover == "ProviderUnavailable"
    up = FallbackProvider(MockProvider(reply="from the primary"), good)
    assert up.complete("s", "u").text == "from the primary" and up.last_failover is None
    bad_answer = FallbackProvider(MockProvider(fail_with=InvalidModelResponse("empty")), good)
    with pytest.raises(InvalidModelResponse):                  # a content problem is not an outage
        bad_answer.complete("s", "u")

    primary = MockProvider(reply="x")
    assert with_fallback(primary) is primary                   # no GEMINI_API_KEY in tests
    monkeypatch.setenv("GEMINI_API_KEY", "g-test")
    from rag_module.generation.providers import OpenAICompatibleProvider

    real = OpenAICompatibleProvider(api_key="p", model="m", base_url="https://api.groq.com/openai/v1")
    wrapped = with_fallback(real)
    assert isinstance(wrapped, FallbackProvider) and "generativelanguage.googleapis.com" in wrapped.fallback.base_url
    monkeypatch.setenv("NIYAMSETU_FALLBACK_PROVIDER", "off")
    assert with_fallback(real) is real


# --------------------------------------------------------------------------- #
# G. Ask routes discovery requests to the Discovery agent
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("question, wanted", [
    ("Find the latest PM-KISAN guidelines", "discover"),
    ("search for RBI circular on Kisan Credit Card", "discover"),
    ("latest notification on fertiliser subsidy", "discover"),
    ("what changed in the new version", "compare"),
])
def test_discovery_questions_are_routed_by_rules(question, wanted):
    from backend.app.agents.intent import classify_intents

    intent, usage = classify_intents(question, {})
    assert wanted in intent.intents and usage.get("llm_calls", 0) == 0


# --------------------------------------------------------------------------- #
# H. The whole discovery workflow against real PostgreSQL
# --------------------------------------------------------------------------- #

@pytest.mark.integration
def test_discover_verify_add_on_postgres(tmp_path):
    from sqlalchemy import text

    from backend.app.db.config import assert_is_test_url
    from backend.app.db.config import test_database_url as resolve
    from backend.app.db.engine import connection
    from backend.app.db.migrate import migrate
    from backend.app.discovery.service import DiscoveryError, DiscoveryService

    url = resolve()
    if not url:
        pytest.skip("NIYAMSETU_TEST_DATABASE_URL is not set")
    assert_is_test_url(url)
    migrate(url)
    run = uuid.uuid4().hex[:10]
    pdf_url = f"https://pmkisan.gov.in/test-{run}/guidelines.pdf"
    page_url = f"https://agriwelfare.gov.in/test-{run}/circulars"
    unique_pdf = build_pdf_bytes([[
        "Government of India", "Ministry of Agriculture & Farmers Welfare",
        f"F. No. {run}/2019-Credit dated 21.06.2019", "Operational Guidelines for the Income Support Scheme",
        "1. All landholding farmer families shall be eligible for the benefit.", f"Run {run}."]])

    class Search:
        def search(self, query, limit=8):
            return [SearchHit(url=pdf_url, title="Income support guidelines", found_via="tavily"),
                    SearchHit(url="https://blog.example.com/pm-kisan", title="Blog", found_via="tavily")]

    def fetch(target):
        if target == pdf_url:
            return target, unique_pdf, "application/pdf"
        if target == page_url:
            return target, (f'<html><a href="/test-{run}/annex.pdf">Annexure</a>'
                            '<a href="https://evil.example/x.pdf">x</a></html>').encode(), "text/html"
        if target.endswith("scanned.pdf"):
            return target, build_pdf_bytes([[]]), "application/pdf"
        raise FetchRefused("the site answered HTTP 404")

    settings = SimpleNamespace(processed_dir=tmp_path / "processed", raw_dir=tmp_path / "raw",
                               max_upload_bytes=20 * 1024 * 1024)
    service = DiscoveryService(url, tavily=Search(), fetch=fetch, settings=settings)
    contact = f"disc-{run}@example.test"

    try:
        found = service.discover(f"income support {run}", contact)
        assert found["rejected_non_official"] == 1
        row = next(r for r in found["results"] if r["url"] == pdf_url)
        assert row["status"] == "DISCOVERED" and row["in_library"] is False      # found is not verified

        checked = service.verify(pdf_url, contact)
        assert checked["status"] == "VERIFIED" and checked["publication_date"] == "2019-06-21"
        assert checked["authority"].startswith("Ministry of Agriculture") and checked["authority_basis"] == "document_text"

        added = service.add(pdf_url, contact)
        assert added["status"] == "PROCESSED" and added["document_id"] and added["added"] == "ingested"
        again = service.add(pdf_url, f"other-{run}@example.test")                # same file, second account
        assert again["added"] == "already_stored" and again["document_id"] == added["document_id"]
        again_found = service.discover(f"income support {run}", contact)["results"]
        assert next(r for r in again_found if r["url"] == pdf_url)["in_library"] is True

        page = service.verify(page_url, contact)
        assert page["status"] == "PENDING_VERIFICATION" and [a["url"] for a in page["attachments"]] == [
            f"https://agriwelfare.gov.in/test-{run}/annex.pdf"]
        scanned = service.verify(f"https://pmkisan.gov.in/test-{run}/scanned.pdf", contact)
        assert scanned["status"] == "REJECTED" and "no readable text" in scanned["status_reason"]
        gone = service.verify(f"https://pmkisan.gov.in/test-{run}/missing.pdf", contact)
        assert gone["status"] == "PENDING_VERIFICATION" and "404" in gone["status_reason"]
        with pytest.raises(DiscoveryError):
            service.add(f"https://pmkisan.gov.in/test-{run}/scanned.pdf", contact)
        with pytest.raises(DiscoveryError):
            service.verify("https://example.com/x.pdf", contact)

        with connection(url) as conn:
            runs = conn.execute(text("SELECT operation, account_ref, steps FROM supervisor_runs WHERE account_ref = :a"),
                                {"a": __import__("backend.app.supervisor.audit", fromlist=["x"]).account_ref(contact)}).all()
            events = conn.execute(text("SELECT kind, detail FROM app_events WHERE request_id IN "
                                       "(SELECT request_id FROM supervisor_runs WHERE account_ref = :a)"),
                                  {"a": runs[0][1]}).all()
        assert runs and all(r[0] == "discovery" for r in runs)
        assert {"document_discovered", "document_verified", "document_ingested"} <= {e[0] for e in events}
        assert contact not in str(runs) and contact not in str(events)
    finally:
        # Ownership rows outlive a test database reset (they key on public ids, not
        # foreign keys), so a leftover row would hide another test's DOC-0001.
        from backend.app.db.engine import transaction
        from backend.app.supervisor.audit import account_ref

        refs = [account_ref(contact), account_ref(f"other-{run}@example.test")]
        with transaction(url) as conn:
            conn.execute(text("DELETE FROM user_documents WHERE user_contact IN (:a, :b)"),
                         {"a": contact, "b": f"other-{run}@example.test"})
            conn.execute(text("DELETE FROM discovered_documents WHERE url LIKE :u"), {"u": f"%test-{run}%"})
            conn.execute(text("DELETE FROM app_events WHERE account_ref = ANY(:r)"), {"r": refs})
            conn.execute(text("DELETE FROM supervisor_runs WHERE account_ref = ANY(:r)"), {"r": refs})
