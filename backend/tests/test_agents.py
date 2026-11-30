"""The agent layer: intent routing, tools, deterministic eligibility, the
supervisor's plans, failure recovery, verification and the API.

No language model and no network. The model, the Ask route and the services are
replaced with fakes; the model fake subclasses ``BaseLLMProvider`` so a wrong
method name fails here instead of hiding a bug.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from backend.app.agents import tools as tools_module
from backend.app.agents.conditions import evaluate_conditions, extract_conditions
from backend.app.agents.intent import classify_intents
from backend.app.agents.orchestrator import Supervisor
from backend.app.agents.schemas import (
    AgentAskRequest,
    ComparisonResult,
    DocumentRef,
    EvidencePassage,
)
from backend.app.agents.tools import (
    TOOLS,
    DocumentsOut,
    ToolContext,
    ToolError,
    _pick_pair,
    call_tool,
    curated_scheme_named,
)
from backend.app.persona.rules import Known
from rag_module.generation.providers import BaseLLMProvider, LLMResult


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


class FakeRouter(BaseLLMProvider):
    name = "fake"

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls = 0

    def complete(self, system_prompt, user_prompt, *, temperature=0.0, max_tokens=800, timeout_seconds=60.0):
        self.calls += 1
        return LLMResult(text=self.reply, model="fake-router", provider="fake")


class FakeAskService:
    def __init__(self, passages: List[Any] = ()) -> None:
        self.passages = list(passages)
        self.queries: List[Any] = []

    def retrieve(self, query):
        self.queries.append(query)
        return self.passages


class FakeFacts:
    def __init__(self, confirmed=None):
        self._confirmed = dict(confirmed or {})
        self.proposed: List[tuple] = []

    def confirmed(self, contact):
        return dict(self._confirmed)

    def propose(self, contact, key, value, said):
        self.proposed.append((key, value))
        return True


def evidence(text: str, clause="CLS-0000001", doc="DOC-0001", page=2) -> EvidencePassage:
    return EvidencePassage(clause_id=clause, document_id=doc, version_id="VER-0001",
                           page_start=page, page_end=page, text=text)


def ctx(**kw) -> ToolContext:
    base = dict(contact="a@example.test", profile={}, url=None, ask_service=FakeAskService(),
                fact_store=FakeFacts(), _hidden=set())
    base.update(kw)
    return ToolContext(**base)


def swap_tool(monkeypatch, name: str, fn) -> None:
    monkeypatch.setitem(TOOLS, name, dataclasses.replace(TOOLS[name], fn=fn))


# --------------------------------------------------------------------------- #
# Intent
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("question, expected", [
    ("hi", ["conversation"]),
    ("which schemes suit me", ["scheme_discovery"]),
    ("My family earns 3 lakh a year", ["memory"]),
    ("What is the stipend under PM Internship?", ["question"]),
    ("Am I eligible for this scheme?", ["eligibility"]),
    # About the policy, not the reader: answered from the document, not checked by rules.
    ("Who is not eligible for PM-KISAN?", ["question"]),
    ("What are the eligibility criteria?", ["question"]),
    ("kya main eligible hoon", ["eligibility"]),
    ("How do I apply and what is the last date?", ["guidance"]),
    ("kaun se documents chahiye", ["guidance"]),
    ("What changed between the 2018 and 2019 circular?", ["compare"]),
    ("any new alerts?", ["updates"]),
    ("I am a 22-year-old student. Am I eligible for this scheme, what documents do I need, "
     "and how has the latest version changed?", ["eligibility", "guidance", "compare"]),
])
def test_rules_route_single_and_multiple_intents(question, expected):
    result, usage = classify_intents(question, {"occupation": "Student"})
    assert result.intents == expected
    assert usage["llm_calls"] == 0


def test_multi_intent_keeps_each_part_and_the_context_reference():
    result, _ = classify_intents("Am I eligible for this scheme, and what documents do I need?")
    assert result.refers_to_context
    assert "documents" in result.sub_questions["guidance"]
    assert "eligible" in result.sub_questions["eligibility"]


def test_years_and_stated_facts_are_extracted_without_values_in_the_result():
    result, _ = classify_intents("I am 22 years old. What changed from 2018 to 2019?")
    assert result.years == ["2018", "2019"]
    assert result.stated_fact_keys == ["age"]


def test_the_router_model_is_used_only_when_rules_are_unsure(monkeypatch):
    router = FakeRouter('{"intents": ["guidance", "eligibility"]}')
    classify_intents("What documents do I need?", router=router)
    assert router.calls == 0  # rules were confident
    vague = ("So my situation is complicated, my uncle runs a small shop in the village near the canal "
             "and my cousin studies far away")
    result, usage = classify_intents(vague, router=router)
    assert router.calls == 1 and usage["llm_calls"] == 1
    assert result.method == "rules+llm"
    assert set(result.intents) >= {"guidance", "eligibility"}


def test_invalid_router_output_falls_back_to_rules(monkeypatch):
    vague = ("So my situation is complicated, my uncle runs a small shop in the village near the canal "
             "and my cousin studies far away")
    for reply in ("not json", '{"intents": ["delete_everything"]}'):
        result, _ = classify_intents(vague, router=FakeRouter(reply))
        assert result.method == "rules"
    monkeypatch.setenv("NIYAMSETU_AGENT_INTENT_LLM", "off")
    router = FakeRouter('{"intents": ["guidance"]}')
    classify_intents(vague, router=router)
    assert router.calls == 0


# --------------------------------------------------------------------------- #
# Deterministic eligibility from an uploaded document
# --------------------------------------------------------------------------- #


SCHEME_TEXT = (
    "Eligibility. Applicants should be aged between 18 to 25 years at the time of application. "
    "The annual family income should not exceed Rs. 2.5 lakh. "
    "Students must have secured at least 60% marks in the qualifying examination. "
    "The applicant must be a resident of Punjab."
)


def test_conditions_are_parsed_with_their_exact_sentence_and_page():
    pairs = extract_conditions([evidence(SCHEME_TEXT, page=4)])
    by_id = {c.id: c for c, _ in pairs}
    assert {"age_range", "income_max", "marks_min"} <= set(by_id)
    assert by_id["age_range"].label == "Aged 18 to 25"
    assert by_id["income_max"].label == "Family income up to ₹250,000 a year"
    for condition, _ in pairs:
        assert condition.quote in SCHEME_TEXT and condition.page == 4
    residence = [c for c, test in pairs if test is None]
    assert residence and "resident of Punjab" in residence[0].quote
    assert residence[0].status == "NEEDS_VERIFICATION"


def test_verdicts_are_rules_and_missing_facts_stay_unknown():
    pairs = extract_conditions([evidence(SCHEME_TEXT)])
    known = {"age": Known("22"), "family_income": Known("300000")}
    result = evaluate_conditions(pairs, known, scheme="X", title="X", document_id="DOC-0001")
    status = {c.id: c.status for c in result.conditions}
    assert status["age_range"] == "SATISFIED"
    assert status["income_max"] == "NOT_SATISFIED"
    assert status["marks_min"] == "UNKNOWN"
    assert result.overall == "not_eligible"

    result = evaluate_conditions(pairs, {"age": Known("22")}, scheme="X", title="X", document_id="DOC-0001")
    assert result.overall == "needs_info"
    assert {q["fact_key"] for q in result.questions} == {"family_income", "exam_marks"}


def test_monthly_income_and_nonsense_are_not_read_as_conditions():
    pairs = extract_conditions([evidence("A stipend of Rs. 5,000 per month is paid. Income up to Rs 10000 per month.")])
    assert not [c for c, t in pairs if c.fact_key == "family_income"]
    assert evaluate_conditions([], {}, scheme="X", title="X", document_id=None).overall == "no_conditions_found"


def test_a_percentage_that_is_not_about_marks_is_not_a_marks_condition():
    """Found in the browser: a bank circular's lending share became 'At least 25% marks'."""
    pairs = extract_conditions([evidence(
        "Banks should ensure that at least 25% of the credit is extended to the identified districts.")])
    assert not [c for c, t in pairs if c.fact_key == "exam_marks"]


def test_curated_rules_need_a_distinctive_name():
    assert curated_scheme_named("AICTE Internship Policy") is None
    assert curated_scheme_named("Am I eligible for the scholarship?") is None
    assert curated_scheme_named("PM Internship scheme").id == "pib-pm-internship"
    assert curated_scheme_named("PM-KISAN guidelines").id == "pm-kisan-guidelines"


def test_curated_eligibility_maps_to_four_statuses():
    c = ctx(fact_store=FakeFacts({"family_income": "300000"}))
    out = call_tool("evaluate_eligibility", c, {"scheme_id": "pm-usp-csss-guidelines",
                                                "stated_facts": {"class12_percentile": "86"}})
    assert out.ok
    statuses = {x.id: x.status for x in out.output.conditions}
    assert statuses["income"] == "SATISFIED" and statuses["percentile"] == "SATISFIED"
    assert statuses["regular"] == "UNKNOWN"
    assert any(s == "NEEDS_VERIFICATION" for s in statuses.values())
    assert out.output.source == "curated_rules"


# --------------------------------------------------------------------------- #
# Tool registry
# --------------------------------------------------------------------------- #


def test_registry_has_the_fifteen_tools_and_validates_arguments():
    assert set(TOOLS) == {
        "search_documents", "search_schemes", "retrieve_policy_evidence", "compare_policy_versions",
        "evaluate_eligibility", "get_application_guidance", "check_policy_updates",
        "retrieve_user_profile", "verify_citations",
        "extract_change_impacts", "identify_affected_groups", "assess_user_policy_impact",
        "explain_policy_impact", "retrieve_impact_evidence", "refresh_user_impact_assessments"}
    c = ctx()
    bad = call_tool("compare_policy_versions", c, {"document_id": "DROP TABLE documents"})
    assert not bad.ok and bad.error_code == "INVALID_ARGUMENTS"
    extra = call_tool("retrieve_policy_evidence", c, {"query": "x y", "sql": "select 1"})
    assert extra.error_code == "INVALID_ARGUMENTS"
    assert call_tool("run_python", c, {}).error_code == "UNKNOWN_TOOL"


def test_another_accounts_document_is_refused_like_a_missing_one():
    c = ctx(_hidden={"DOC-0009"})
    for name, args in [
        ("retrieve_policy_evidence", {"query": "income limit", "document_ids": ["DOC-0009"]}),
        ("compare_policy_versions", {"document_id": "DOC-0009"}),
        ("evaluate_eligibility", {"document_id": "DOC-0009"}),
        ("get_application_guidance", {"document_id": "DOC-0009"}),
    ]:
        out = call_tool(name, c, args)
        assert not out.ok and out.error_code == "DOCUMENT_NOT_FOUND", name
    assert c.ask_service.queries == []


def test_a_crashing_tool_is_an_outcome_not_an_exception(monkeypatch):
    def boom(ctx, args):
        raise RuntimeError("database went away")

    swap_tool(monkeypatch, "search_schemes", boom)
    out = call_tool("search_schemes", ctx(), {})
    assert not out.ok and out.error_code == "TOOL_FAILED" and "database" not in (out.error or "")


def test_guidance_quotes_documents_steps_and_deadlines():
    text = ("Applicants must upload an income certificate and Aadhaar card. "
            "Apply online through the National Scholarship Portal. "
            "The last date for submission is 31 October.")
    out = call_tool("get_application_guidance", ctx(), {"evidence": [evidence(text).model_dump()]})
    kinds = {i.kind for i in out.output.items}
    assert kinds == {"document", "step", "deadline"}
    assert all(i.text in text and i.page == 2 for i in out.output.items)


def test_pair_choice_prefers_named_years_then_the_latest_consecutive():
    pairs = [
        {"base_version_id": "VER-2", "compare_version_id": "VER-3", "base_label": "2018", "compare_label": "2019", "consecutive": True},
        {"base_version_id": "VER-1", "compare_version_id": "VER-3", "base_label": "2017", "compare_label": "2019", "consecutive": False},
        {"base_version_id": "VER-1", "compare_version_id": "VER-2", "base_label": "2017", "compare_label": "2018", "consecutive": True},
    ]
    assert _pick_pair(pairs, [])["base_version_id"] == "VER-2"
    assert _pick_pair(pairs, ["2017", "2018"])["compare_version_id"] == "VER-2"
    assert _pick_pair(pairs, ["2017", "2019"])["base_version_id"] == "VER-1"


def test_citation_verifier_checks_clause_document_page_quote_and_figures(monkeypatch):
    stored = {"CLS-0000001": {"public_id": "CLS-0000001", "text": "The stipend is Rs. 5,000 per month for 12 months.",
                              "page_start": 2, "page_end": 3, "document_id": "DOC-0001"}}
    monkeypatch.setattr(tools_module, "_stored_clauses", lambda ctx, ids: {i: stored[i] for i in ids if i in stored})
    base = {"clause_id": "CLS-0000001", "document_id": "DOC-0001", "page_number": 2}
    citations = [
        {**base, "marker": "S1", "quote": "The stipend is Rs. 5,000 per month"},
        {**base, "marker": "S2", "quote": "The stipend is Rs. 9,000"},
        {**base, "marker": "S3", "quote": "for 12 months", "page_number": 7},
        {**base, "marker": "S4", "quote": "for 12 months", "document_id": "DOC-0002"},
        {"clause_id": "CLS-0000099", "document_id": "DOC-0001", "marker": "S5", "quote": "x"},
    ]
    out = call_tool("verify_citations", ctx(), {
        "answer": "You get Rs. 5,000 a month [S1] for 18 months [S6].", "citations": citations})
    result = out.output
    assert [c.ok for c in result.citation_checks] == [True, False, False, False, False]
    assert result.unknown_markers == ["S6"]
    assert "18" in result.unsupported_figures
    assert result.status == "partially_verified"


# --------------------------------------------------------------------------- #
# Supervisor
# --------------------------------------------------------------------------- #


def answer_stub(calls: List[Dict[str, Any]], **extra):
    def answer(request):
        calls.append(request)
        return {"kind": "answer", "question": request["question"], "answer": "Here [S1].",
                "status": "answered", "sufficient_evidence": True, "generation_mode": "llm",
                "citations": [], "passages": [], "warnings": [], "diagnostics": {
                    "generation": {"prompt_tokens": 100, "completion_tokens": 20}}, **extra}
    return answer


def fake_docs(monkeypatch, docs: List[DocumentRef]):
    swap_tool(monkeypatch, "search_documents", lambda ctx, args: DocumentsOut(documents=docs))


def test_a_greeting_goes_straight_to_ask_with_no_extra_calls():
    calls: List[Dict[str, Any]] = []
    events: List[Dict[str, Any]] = []
    out = Supervisor(ctx(), answer=answer_stub(calls), emit=events.append).run(AgentAskRequest(question="hi"))
    assert len(calls) == 1 and calls[0]["personalize"] is True
    assert out["agent"]["intents"] == ["conversation"]
    assert [e["status"] for e in events if e["type"] == "step"][:2] == ["running", "done"]


def test_a_multi_intent_request_runs_every_needed_agent_once(monkeypatch):
    doc = DocumentRef(document_id="DOC-0001", title="Scholarship Guidelines", version_count=2)
    fake_docs(monkeypatch, [doc, DocumentRef(document_id="DOC-0002", title="Other")])
    swap_tool(monkeypatch, "retrieve_policy_evidence",
              lambda ctx, args: tools_module.EvidenceOut(passages=[evidence(SCHEME_TEXT)]))
    swap_tool(monkeypatch, "compare_policy_versions", lambda ctx, args: ComparisonResult(
        status="compared", document_id=args.document_id, headline="2 changes.",
        base_version={"version_id": "VER-1", "version_label": "2023"},
        compare_version={"version_id": "VER-2", "version_label": "2024"},
        rows=[{"category": "Money", "before": "Rs 2 lakh", "after": "Rs 2.5 lakh"}]))
    monkeypatch.setattr(tools_module, "_stored_clauses", lambda ctx, ids: {})
    calls: List[Dict[str, Any]] = []
    facts = FakeFacts()
    c = ctx(fact_store=facts)
    out = Supervisor(c, answer=answer_stub(calls)).run(AgentAskRequest(
        question="I am 22 years old. Am I eligible for this scheme, what documents do I need, "
                 "and how has the latest version changed?",
        context_document_id="DOC-0001"))
    agent = out["agent"]
    assert agent["intents"] == ["eligibility", "guidance", "compare"]
    assert agent["document"]["document_id"] == "DOC-0001"
    assert {"evaluate_eligibility", "compare_policy_versions", "get_application_guidance",
            "verify_citations"} <= set(agent["tools"])
    assert len(calls) == 1 and calls[0]["document_id"] == "DOC-0001" and calls[0]["personalize"] is False
    card = out["eligibility"][0]
    age = next(ch for ch in card["checks"] if ch["label"] == "Aged 18 to 25")
    assert age["condition_status"] == "SATISFIED" and "this message" in age["value_from"]
    assert agent["comparison"]["rows"][0]["after"] == "Rs 2.5 lakh"
    assert ("age", "22") in facts.proposed and out["memory"]["proposed"]
    assert agent["metrics"]["llm_calls"] == 1 and agent["metrics"]["prompt_tokens"] == 100
    assert [s["id"] for s in agent["plan"]][-1] == "verify"


def test_does_it_affect_me_runs_the_impact_engine_not_the_document_model(monkeypatch):
    """'...and does any of it affect me?' is answered by the impact tools; the
    written-answer model is not asked to re-read the new version."""
    from backend.app.agents.impact_tools import Out

    fake_docs(monkeypatch, [DocumentRef(document_id="DOC-0001", title="PM-KISAN", version_count=2)])
    seen = {}

    def assess(ctx, args):
        seen["assess"] = args
        return Out(results=[], counts={"DIRECT_IMPACT": 0, "POSSIBLE_IMPACT": 1, "NO_DEMONSTRATED_IMPACT": 1,
                                       "INSUFFICIENT_EVIDENCE": 0},
                   missing=[{"key": "nri_family", "label": "NRI family member", "changes": 1}],
                   hypothetical=False, profile_used=[], usage={})

    def explain(ctx, args):
        return Out(text="The newer version adds an exclusion for NRI families; it may affect you [E1].",
                   status="verified", usage={"llm_calls": 1, "prompt_tokens": 10, "completion_tokens": 5},
                   markers={"E1": {"clause_id": "CLS-0000001", "quote": "NRIs shall be excluded",
                                   "document_id": "DOC-0001", "version_id": "VER-2", "page": 3,
                                   "headline": "New provision"}})

    swap_tool(monkeypatch, "assess_user_policy_impact", assess)
    swap_tool(monkeypatch, "explain_policy_impact", explain)
    stored = {"CLS-0000001": {"public_id": "CLS-0000001", "text": "Families of NRIs shall be excluded from any benefit.",
                              "page_start": 3, "page_end": 3, "document_id": "DOC-0001"}}
    monkeypatch.setattr(tools_module, "_stored_clauses", lambda ctx, ids: {i: stored[i] for i in ids if i in stored})
    calls: List[Dict[str, Any]] = []
    out = Supervisor(ctx(profile={"primary_occupation": "Farmer", "state": "Rajasthan"}),
                     answer=answer_stub(calls)).run(AgentAskRequest(
        question="What changed in the latest version, and does any of it affect me?", document_id="DOC-0001"))
    agent = out["agent"]
    assert agent["intents"] == ["impact"] and calls == []
    assert {"assess_user_policy_impact", "explain_policy_impact"} <= set(agent["tools"])
    assert seen["assess"].document_id == "DOC-0001"
    assert "[S1]" in out["answer"] and out["citations"][0]["page_start"] == 3
    assert agent["verification"]["status"] == "verified"  # the marker's quote is in the stored clause
    assert agent["impact"]["missing"][0]["key"] == "nri_family"


def test_a_hypothetical_reader_is_assessed_without_saved_facts(monkeypatch):
    from backend.app.agents.impact_tools import Out

    fake_docs(monkeypatch, [DocumentRef(document_id="DOC-0001", title="PM-KISAN", version_count=2)])
    seen = {}
    swap_tool(monkeypatch, "assess_user_policy_impact",
              lambda ctx, args: seen.setdefault("a", args) and Out(results=[], counts={}, missing=[], usage={}))
    swap_tool(monkeypatch, "explain_policy_impact", lambda ctx, args: Out(text="", status="rules", markers={}))
    Supervisor(ctx(), answer=answer_stub([])).run(AgentAskRequest(
        question="Does the new rule apply to farmers in Rajasthan?", document_id="DOC-0001"))
    assert seen["a"].as_group == "Farmer" and seen["a"].as_state == "Rajasthan"


def test_missing_document_asks_which_one(monkeypatch):
    fake_docs(monkeypatch, [DocumentRef(document_id="DOC-0001", title="A", version_count=2),
                            DocumentRef(document_id="DOC-0002", title="B", version_count=2)])
    calls: List[Dict[str, Any]] = []
    out = Supervisor(ctx(), answer=answer_stub(calls)).run(AgentAskRequest(question="What changed in it?"))
    assert out["kind"] == "clarification" and not calls
    assert [c["document_id"] for c in out["agent"]["clarification"]["choices"]] == ["DOC-0001", "DOC-0002"]


def test_compare_with_one_versioned_document_picks_it(monkeypatch):
    fake_docs(monkeypatch, [DocumentRef(document_id="DOC-0001", title="A"),
                            DocumentRef(document_id="DOC-0002", title="B", version_count=3)])
    seen = []
    swap_tool(monkeypatch, "compare_policy_versions",
              lambda ctx, args: seen.append(args.document_id) or ComparisonResult(status="single_version"))
    Supervisor(ctx(), answer=answer_stub([])).run(AgentAskRequest(question="Compare the versions"))
    assert seen == ["DOC-0002"]


def test_one_failing_agent_is_retried_and_does_not_sink_the_answer(monkeypatch):
    fake_docs(monkeypatch, [DocumentRef(document_id="DOC-0001", title="Scholarship", version_count=2)])
    swap_tool(monkeypatch, "retrieve_policy_evidence", lambda ctx, args: tools_module.EvidenceOut(passages=[]))
    attempts = []

    def broken(ctx, args):
        attempts.append(1)
        raise RuntimeError("alignment crashed")

    swap_tool(monkeypatch, "compare_policy_versions", broken)
    out = Supervisor(ctx(), answer=answer_stub([])).run(AgentAskRequest(
        question="What documents do I need and what changed in the latest version?", document_id="DOC-0001"))
    assert len(attempts) == 2  # one bounded retry
    compare_step = next(s for s in out["agent"]["trace"] if s["step"] == "compare")
    assert compare_step["status"] == "failed"
    assert out["answer"]  # the guidance part still answered


def test_a_failed_citation_is_removed_before_the_user_sees_it(monkeypatch):
    monkeypatch.setattr(tools_module, "_stored_clauses", lambda ctx, ids: {})
    cite = {"clause_id": "CLS-0000404", "document_id": "DOC-0001", "quote": "made up", "marker": "S1"}
    out = Supervisor(ctx(), answer=answer_stub([], citations=[cite])).run(
        AgentAskRequest(question="What is the stipend?"))
    assert out["citations"] == []
    assert out["agent"]["verification"]["status"] == "unverified"
    assert any("failed verification" in w for w in out["warnings"])


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #


@pytest.fixture()
def client(monkeypatch):
    from backend.app.api.main import create_app
    from backend.app.ask.api import get_ask_service_dependency

    class Service:
        repository = type("R", (), {"url": None})()

    monkeypatch.setattr("backend.app.agents.api.get_router_provider", lambda: None)
    monkeypatch.setattr("backend.app.api.visibility.hidden_document_ids", lambda owner, url=None: set())
    app = create_app()
    app.dependency_overrides[get_ask_service_dependency] = lambda: Service()
    return TestClient(app)


def test_tools_endpoint_publishes_the_registry(client):
    body = client.get("/api/agent/tools").json()
    assert body["framework"] == "native"
    assert len(body["tools"]) == 15 and all("input_schema" in t for t in body["tools"])


def test_agent_ask_streams_real_steps_then_the_result(client):
    with client.stream("POST", "/api/agent/ask", json={"question": "hi"}) as response:
        assert response.headers["content-type"].startswith("application/x-ndjson")
        events = [json.loads(line) for line in response.iter_lines() if line]
    assert [e["type"] for e in events][-1] == "result"
    assert any(e["type"] == "step" and e["status"] == "done" for e in events)
    result = events[-1]["response"]
    assert result["kind"] == "greeting" and result["agent"]["intents"] == ["conversation"]


def test_agent_ask_validates_input(client):
    assert client.post("/api/agent/ask?stream=false", json={"question": ""}).status_code == 422
    assert client.post("/api/agent/ask?stream=false", json={"question": "hi", "sql": "x"}).status_code == 422
    ok = client.post("/api/agent/ask?stream=false", json={"question": "hi"})
    assert ok.status_code == 200 and ok.json()["agent"]["metrics"]["llm_calls"] == 0


def test_a_negated_fact_is_not_read_as_its_opposite():
    """Found by the live evaluation: this sentence produced a false 'Not eligible'."""
    from backend.app.persona.facts import extract_facts

    facts = {f.key: f.value for f in extract_facts(
        "We own cultivable land and nobody in my family pays income tax.")}
    assert facts == {"owns_farmland": "yes", "pays_income_tax": "no"}
    assert {f.key: f.value for f in extract_facts("My family pays income tax.")} == {"pays_income_tax": "yes"}


def test_tool_error_type_is_exported():
    assert issubclass(ToolError, Exception)
