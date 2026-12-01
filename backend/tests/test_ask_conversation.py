"""Conversation turns, per-account isolation in Ask, and the import guard.

No database and no model: the service is the scripted one from
``test_ask_api``, and the profile/name/ownership lookups are monkeypatched.
"""

from __future__ import annotations

import pytest

import backend.app.ask.api as ask_api
from backend.app.ask.conversation import classify, reply_for, schemes_for
from backend.app.ask.service import AskService
from backend.tests.test_ask_api import FakeRepository, make_client
from rag_module.generation.providers import MockProvider

ROHIT = {
    "state": "Rajasthan",
    "age_group": "18–25",
    "primary_occupation": "Farmer",
    "annual_income": "Below ₹1 lakh",
}


# ----------------------------------------------------------- classification


@pytest.mark.parametrize("q", ["hi", "Hii!", "hello there", "namaste", "Good morning"])
def test_greetings(q):
    assert classify(q, ROHIT) == "greeting"


@pytest.mark.parametrize(
    "q",
    [
        "which policies suits me",
        "what can I do",
        "acc to me which govt policy should help me to earn wages",
        "explain best policies for me so that i can improve my salary",
    ],
)
def test_requests_for_suggestions(q):
    assert classify(q, ROHIT) == "recommendations"


@pytest.mark.parametrize(
    "q",
    [
        "Who is eligible for PM-KISAN?",
        "what is the premium under PMFBY",
        "summarise this document",
        "hi what is kcc",
    ],
)
def test_real_questions_go_to_the_grounded_pipeline(q):
    assert classify(q, ROHIT) is None


# ------------------------------------------------------------------ replies


def test_greeting_uses_the_profile_and_name():
    reply = reply_for("greeting", ROHIT, "Rohit")
    assert reply.answer.startswith("Hi Rohit!")
    assert "farmer from Rajasthan" in reply.answer and "18–25" in reply.answer
    assert reply.suggested_questions


def test_farmer_gets_official_farmer_schemes_with_links():
    cards = schemes_for(ROHIT)
    assert cards and all(c["url"].startswith("https://") for c in cards)
    assert any("PM-KISAN" in c["title"] for c in cards)


def test_student_gets_student_schemes_only():
    ids = [c["id"] for c in reply_for("recommendations", {"primary_occupation": "Student"}).schemes]
    assert "pm-usp-csss-guidelines" in ids and "pib-pm-internship" in ids
    assert not any("kisan" in i or "kcc" in i for i in ids)


@pytest.mark.parametrize(
    "occupation",
    ["Salaried employee", "Daily-wage worker (दैनिक वेतनभोगी)", "Self-employed / Business owner",
     "Homemaker", "Job seeker", "Retired", "Other"],
)
def test_every_occupation_gets_suggestions(occupation):
    reply = reply_for("recommendations", {"primary_occupation": occupation})
    assert reply.schemes and reply.suggested_questions
    assert all(c["url"].startswith("https://") for c in reply.schemes)


# ---------------------------------------------------------------- endpoints


@pytest.fixture()
def signed_in_farmer(monkeypatch):
    monkeypatch.setattr(ask_api, "get_ask_profile", lambda request: dict(ROHIT))
    monkeypatch.setattr(ask_api, "get_first_name", lambda request: "Rohit")


def test_hi_never_reaches_retrieval_or_the_model(signed_in_farmer):
    provider = MockProvider(reply="should not be called [S1]")
    service = AskService(FakeRepository(), provider=provider, auto_embedder=False)
    body = make_client(service).post("/api/ask", json={"question": "hi"}).json()
    assert body["kind"] == "greeting" and body["status"] == "conversation"
    assert body["answer"].startswith("Hi Rohit!")
    assert body["passages"] == [] and body["citations"] == []
    assert provider.calls == []


def test_suggestions_come_back_as_cards(signed_in_farmer):
    service = AskService(FakeRepository(), provider=MockProvider(reply="x"), auto_embedder=False)
    body = make_client(service).post(
        "/api/ask", json={"question": "which policies suits me"}
    ).json()
    assert body["kind"] == "recommendations"
    assert {"id", "title", "publisher", "summary", "as_of", "url"} <= set(body["schemes"][0])


def test_another_accounts_document_is_never_used(monkeypatch):
    """The stored circular belongs to someone else: Ask must not touch it."""
    monkeypatch.setattr(ask_api, "get_ask_profile", lambda request: {})
    monkeypatch.setattr(ask_api, "hidden_document_ids", lambda owner, url: {"DOC-0001"})
    provider = MockProvider(reply="Banks must set up special cells [S1].")
    service = AskService(FakeRepository(), provider=provider, auto_embedder=False)

    body = make_client(service).post(
        "/api/ask", json={"question": "special cells for credit flow"}
    ).json()

    assert body["passages"] == [] and body["citations"] == []
    assert provider.calls == []


def test_the_owner_still_sees_their_document(monkeypatch):
    monkeypatch.setattr(ask_api, "get_ask_profile", lambda request: {})
    monkeypatch.setattr(ask_api, "hidden_document_ids", lambda owner, url: set())
    provider = MockProvider(reply="Banks must set up special cells [S1].")
    service = AskService(FakeRepository(), provider=provider, auto_embedder=False)
    body = make_client(service).post(
        "/api/ask", json={"question": "special cells for credit flow"}
    ).json()
    assert body["citations"] and body["citations"][0]["document_id"] == "DOC-0001"


def test_import_requires_sign_in(monkeypatch):
    monkeypatch.setattr(ask_api, "viewer_contact", lambda request: "")
    service = AskService(FakeRepository(), provider=MockProvider(reply="x"), auto_embedder=False)
    resp = make_client(service).post("/api/ask/sources/pm-kisan-guidelines/import")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "AUTH_REQUIRED"


def test_import_accepts_only_registry_ids(monkeypatch):
    monkeypatch.setattr(ask_api, "viewer_contact", lambda request: "someone@example.com")
    service = AskService(FakeRepository(), provider=MockProvider(reply="x"), auto_embedder=False)
    resp = make_client(service).post("/api/ask/sources/not-a-registered-source/import")
    assert resp.status_code == 404
