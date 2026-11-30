"""Persona memory: reading facts, the eligibility rules and their sources."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from backend.app.persona.chat import is_eligibility_question, persona_turn
from backend.app.persona.facts import FACTS, describe_fact, extract_facts, normalise_value
from backend.app.persona.rules import SCHEMES, Known, evaluate, evaluate_all, known_values

REPO = Path(__file__).resolve().parents[2]


def read(message):
    return {f.key: f.value for f in extract_facts(message)}


@pytest.mark.parametrize("message,expected", [
    ("My family earns 3 lakh a year.", {"family_income": "300000"}),
    ("my parents' income is Rs 4,50,000", {}),
    ("my family income is Rs 4,50,000 per year", {"family_income": "450000"}),
    ("My parents earn 25,000 a month", {"family_income": "300000"}),
    ("meri family income 2.5 lakh hai", {"family_income": "250000"}),
    ("I am 20 years old", {"age": "20"}),
    ("I'm 22, can I apply for the internship?", {"age": "22"}),
    ("I am in the 85th percentile", {"class12_percentile": "85"}),
    ("my attendance is 80%", {"attendance": "80"}),
    ("I have completed MBA", {"qualification": "postgraduate"}),
    ("I am a full-time student", {"full_time_study": "yes"}),
    ("I don't have a full-time job", {"full_time_job": "no"}),
    ("I am doing a distance course", {"study_mode": "distance"}),
    ("my father is a government employee", {"family_govt_job": "yes"}),
    ("nobody in my family is a government employee", {"family_govt_job": "no"}),
    ("We own 2 acres of land", {"owns_farmland": "yes"}),
    ("my family does not pay income tax", {"pays_income_tax": "no"}),
    ("I don't get any other scholarship", {"other_scholarship": "no"}),
])
def test_statements_are_read(message, expected):
    assert read(message) == expected


@pytest.mark.parametrize("message", [
    "What is the income limit for the scholarship?",
    "If my family income is 3 lakh, can I apply?",
    "Can my family earn 8 lakh and still be eligible?",
    "Is 21 the minimum age?",
    "Suppose I am 25 years old",
    "The scheme is for people whose family income is 3 lakh",
    "I have 80% marks",
    "Tell me about the scholarship for students",
    "I am 85% sure about this",
    "My father earns 3 lakh a year",
])
def test_questions_and_hypotheticals_are_not_facts(message):
    assert read(message) == {}


def test_marks_are_not_mistaken_for_attendance():
    assert read("I got 72% in my last annual exam") == {"exam_marks": "72"}


@pytest.mark.parametrize("key,value,stored", [
    ("family_income", "3 lakh", "300000"), ("family_income", "450000", "450000"),
    ("age", "21", "21"), ("age", "200", None), ("attendance", "101", None),
    ("qualification", "Graduate", "graduate"), ("qualification", "wizard", None),
    ("nonsense", "1", None),
])
def test_values_are_validated(key, value, stored):
    assert normalise_value(key, value) == stored


def test_money_is_shown_the_indian_way():
    assert describe_fact("family_income", "4500000") == "₹45,00,000"


# --------------------------------------------------------------------- rules

def scheme(scheme_id):
    return next(s for s in SCHEMES if s.id == scheme_id)


USP, PMIS, KISAN = (scheme(i) for i in
                    ("pm-usp-csss-guidelines", "pib-pm-internship", "pm-kisan-guidelines"))
GOOD_STUDENT = {"class12_percentile": "86", "study_mode": "regular",
                "family_income": "300000", "other_scholarship": "no"}


def verdicts(result):
    return {c["rule_id"]: c["outcome"] for c in result["checks"]}


def test_all_conditions_met_is_never_called_eligible_outright():
    result = evaluate(USP, known_values(GOOD_STUDENT))
    assert result["status"] == "meets_checked"
    assert "Confirm the remaining points" in result["summary"] and result["unchecked"]


@pytest.mark.parametrize("change,rule", [
    ({"family_income": "460000"}, "income"),
    ({"class12_percentile": "80"}, "percentile"),   # "above 80th" excludes 80
    ({"study_mode": "distance"}, "regular"),
    ({"other_scholarship": "yes"}, "no_other"),
])
def test_one_failed_condition_decides(change, rule):
    result = evaluate(USP, known_values({**GOOD_STUDENT, **change}))
    assert result["status"] == "not_eligible" and verdicts(result)[rule] == "not_met"
    assert result["questions"] == []


def test_the_income_limit_includes_the_boundary():
    assert verdicts(evaluate(USP, known_values({"family_income": "450000"})))["income"] == "met"


def test_missing_facts_become_questions():
    result = evaluate(USP, known_values({"family_income": "300000"}))
    assert result["status"] == "needs_info"
    assert [q["fact_key"] for q in result["questions"]] == [
        "class12_percentile", "study_mode", "other_scholarship"]


def test_a_family_total_over_eight_lakh_does_not_fail_the_internship():
    # The rule is about any one member, which a total cannot show.
    result = evaluate(PMIS, known_values({"family_income": "1200000"}))
    assert verdicts(result)["income"] == "unknown"
    assert verdicts(evaluate(PMIS, known_values({"family_income": "700000"})))["income"] == "met"


@pytest.mark.parametrize("group,outcome", [
    ("Under 18", "not_met"), ("18–25", "unknown"), ("26–40", "not_met"), ("Above 60", "not_met")])
def test_a_signup_age_range_decides_only_when_it_can(group, outcome):
    known = known_values({}, {"age_group": group})
    assert verdicts(evaluate(PMIS, known))["age"] == outcome


def test_a_confirmed_age_beats_the_signup_range():
    known = known_values({"age": "22"}, {"age_group": "18–25"})
    assert verdicts(evaluate(PMIS, known))["age"] == "met"


def test_signup_income_is_never_used():
    assert "family_income" not in known_values({}, {"annual_income": "Below ₹1 lakh"})


def test_two_accounts_get_different_correct_results():
    student = {r["scheme_id"]: r for r in evaluate_all(known_values(GOOD_STUDENT), "student")}
    farmer_facts = {"owns_farmland": "yes", "pays_income_tax": "no", "family_govt_job": "no",
                    "monthly_pension": "0", "registered_professional": "no"}
    farmer_results = evaluate_all(known_values(farmer_facts), "farmer")
    farmer = {r["scheme_id"]: r for r in farmer_results}
    assert student[USP.id]["status"] == "meets_checked"
    assert student[KISAN.id]["status"] == "needs_info"
    assert farmer[KISAN.id]["status"] == "meets_checked"
    assert farmer[USP.id]["status"] == "needs_info"
    assert farmer_results[0]["scheme_id"] == KISAN.id, "a farmer's scheme comes first"


@pytest.mark.parametrize("scheme_obj,file", [(USP, "pmusp"), (PMIS, "pmis"), (KISAN, "pmkisan")])
def test_every_rule_quote_is_in_its_source_on_the_stated_page(scheme_obj, file):
    path = REPO / "data" / "eval_corpus" / "raw" / f"{file}.pdf"
    if not path.exists():
        pytest.skip("source PDF is not present (git-ignored)")
    from pypdf import PdfReader

    def key(t):
        return re.sub(r"[^a-z0-9]", "", t.lower())

    pages = [key(p.extract_text() or "") for p in PdfReader(path).pages]
    for rule in scheme_obj.rules:
        assert key(rule.quote) in pages[rule.page - 1], (rule.id, rule.page)
        assert rule.fact in FACTS


# ------------------------------------------------------------------ in chat

class FakeStore:
    def __init__(self, confirmed=None, broken=False):
        self._confirmed, self.broken, self.proposals = confirmed or {}, broken, []

    def confirmed(self, contact):
        if self.broken:
            raise RuntimeError("no table")
        return dict(self._confirmed)

    def propose(self, contact, key, value, said):
        self.proposals.append((contact, key, value))
        return self._confirmed.get(key) != value


STUDENT = {"primary_occupation": "Student"}


def test_a_statement_is_proposed_not_saved():
    store = FakeStore()
    turn = persona_turn("My family earns 3 lakh a year", [], STUDENT, "a@x.in", store)
    assert turn.kind == "memory" and turn.proposed[0]["display"] == "₹3,00,000"
    assert store.proposals == [("a@x.in", "family_income", "300000")]


def test_anonymous_users_have_no_memory():
    store = FakeStore()
    turn = persona_turn("My family earns 3 lakh a year", [], {}, None, store)
    assert turn.kind is None and not turn.proposed and not store.proposals


def test_eligibility_is_answered_by_rules_and_marks_unsaved_facts():
    turn = persona_turn("My family earns 9 lakh a year. Can I apply for the PM-USP scholarship?",
                        [], STUDENT, "a@x.in", FakeStore())
    assert turn.kind == "eligibility"
    income = next(c for c in turn.eligibility[0]["checks"] if c["rule_id"] == "income")
    assert income["outcome"] == "not_met" and "not saved" in income["value_from"]
    assert "not from the AI model" in turn.answer


def test_a_follow_up_names_the_scheme():
    turn = persona_turn("Am I eligible for it?", ["Tell me about the PM Internship Scheme."],
                        STUDENT, "a@x.in", FakeStore())
    assert [r["scheme_id"] for r in turn.eligibility] == [PMIS.id]


@pytest.mark.parametrize("question", [
    "Who can apply for the PM-USP scholarship?", "What is the stipend?",
    "Can I get my original marksheet back from college?"])
def test_ordinary_questions_go_to_the_documents(question):
    turn = persona_turn(question, [], STUDENT, "a@x.in", FakeStore())
    assert turn.kind is None


def test_if_memory_is_unavailable_chat_carries_on():
    turn = persona_turn("Am I eligible for PM-KISAN?", [], {}, "a@x.in", FakeStore(broken=True))
    assert turn.kind is None


def test_eligibility_wording():
    assert is_eligibility_question("do I qualify for the scholarship")
    assert not is_eligibility_question("Who is eligible for the scholarship?")


def test_a_range_is_displayed_readably():
    assert Known(low=18, high=25).display("age") == "between 18 and 25"
