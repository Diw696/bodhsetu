"""The Policy Impact system: extraction, matching, the four verdicts, evidence,
the explainer's checks, freshness, isolation and storage.

Synthetic passages, written for the test -- never presented as real policy.
No model is called except through fakes that subclass ``BaseLLMProvider``.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List

import pytest
from sqlalchemy import text

from backend.app.comparison.change_table import build_change_table
from backend.app.impact.assessor import NO_DEMONSTRATED_WORDING, Person, assess
from backend.app.impact.explainer import explain_impacts, overclaims, pick_for_explanation
from backend.app.impact.extractor import extract_impact, label_with_model, scheme_audience
from backend.app.impact.lexicon import find_groups
from backend.app.impact.schemas import ChangeImpact, ImpactAssessment
from rag_module.generation.providers import BaseLLMProvider, LLMResult


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def side(clause_id, text_, page=2, resolved=True):
    return {"clause_id": clause_id, "text": text_, "page_start": page, "page_end": page, "heading": None,
            "clause_number": None, "evidence": {"status": "resolved" if resolved else "unresolved"}}


def modified(old, new, n=1, **extra):
    return {"change_id": f"MOD-{n}", "change_type": "modified", "old": side(f"CLS-O{n}", old),
            "new": side(f"CLS-N{n}", new), "word_diff": [{"op": "replace", "old": old, "new": new}], **extra}


def added(text_, n=9):
    return {"change_id": f"ADD-{n}", "change_type": "added", "old": None, "new": side(f"CLS-A{n}", text_)}


def removed(text_, n=8):
    return {"change_id": f"REM-{n}", "change_type": "removed", "old": side(f"CLS-R{n}", text_), "new": None}


def impacts_of(*items, groups=("farmer",)) -> List[ChangeImpact]:
    table = build_change_table(list(items), base_version_id="VER-1", compare_version_id="VER-2",
                               base_document_id="DOC-1", compare_document_id="DOC-1")
    by = {i["change_id"]: i for i in items}
    return [extract_impact(r, by[r["change_id"]], base_version_id="VER-1", compare_version_id="VER-2",
                           document_id="DOC-1", scheme_groups=list(groups)) for r in table["rows"]]


def one(*items, **kw) -> ChangeImpact:
    found = impacts_of(*items, **kw)
    assert len(found) == 1, [i.headline for i in found]
    return found[0]


FARMER_RJ = Person({"primary_occupation": "Farmer", "state": "Rajasthan", "age_group": "18–25"}, {})
STUDENT_PB = Person({"primary_occupation": "Student", "state": "Punjab"}, {})
MSME_MH = Person({"primary_occupation": "Self-employed / Business owner", "state": "Maharashtra"}, {})

NRI = added("In case of new beneficiaries, all land holding farmers' families who are Non-resident Indians "
            "shall be excluded from any benefit under the Scheme.")
BENEFIT_RJ = added("Eligible farmers in Rajasthan shall be paid an additional instalment every year.", n=10)


# --------------------------------------------------------------------------- #
# A. Extraction
# --------------------------------------------------------------------------- #


def test_a_new_exclusion_names_its_group_condition_and_evidence():
    impact = one(NRI)
    assert (impact.change_type, impact.direction) == ("EXCLUSION", "INTRODUCED")
    roles = {g.group: g.role for g in impact.affected_groups}
    assert roles["farmer_household"] == "direct"
    assert any(c.fact == "nri_family" and c.test == {"op": "eq", "value": "yes"} for c in impact.conditions)
    assert impact.evidence and all(e.verified for e in impact.evidence)
    assert all(e.quote in NRI["new"]["text"] for e in impact.evidence)
    assert impact.evidence[0].page_start == 2 and impact.evidence[0].clause_id == "CLS-A9"


def test_a_new_benefit_and_a_removed_provision():
    assert (one(BENEFIT_RJ).change_type, one(BENEFIT_RJ).direction) == ("BENEFIT", "INTRODUCED")
    gone = one(removed("Every bank shall publish the list of beneficiaries every quarter on its notice board."))
    assert gone.direction == "REMOVED" and any(g.group == "bank" and g.role == "intermediary"
                                               for g in gone.affected_groups)


def test_a_changed_amount_has_a_direction_only_when_both_sides_say_so():
    impact = one(modified("Farmers can borrow up to Rs. 2 lakh without collateral.",
                          "Farmers can borrow up to Rs. 5 lakh without collateral."))
    assert (impact.change_type, impact.direction) == ("FINANCIAL", "INCREASED")


def test_a_changed_date_is_typed_and_its_kind_kept_apart():
    impact = one(modified("Assam and Meghalaya are exempted from the requirement till 31.3.2020.",
                          "Assam and Meghalaya are exempted from the requirement till 31.3.2021."))
    assert (impact.change_type, impact.direction) == ("DEADLINE", "EXTENDED")
    assert {d.kind for d in impact.dates} == {"temporary_extension"}
    assert impact.states == ["Assam", "Meghalaya"]


def test_a_revision_date_is_never_called_an_effective_date():
    impact = one(modified("OPERATIONAL GUIDELINES (REVISED AS ON 21.6.2019) shall apply to all farmers here.",
                          "OPERATIONAL GUIDELINES (REVISED AS ON 29.03.2020) shall apply to all farmers here."))
    assert all(d.kind != "effective" for d in impact.dates)
    assert any(d.kind == "revision" for d in impact.dates)


def test_an_authority_change_is_administrative():
    impact = one(modified("The plan is approved by the Ministry of Land Resources for these districts.",
                          "The plan is approved by the Ministry of Rural Development for these districts."))
    assert impact.change_type == "ADMINISTRATIVE"


def test_pdf_spacing_is_not_a_change_and_produces_no_impact():
    assert impacts_of(modified("Farmers shall apply online.", "Farm ers shall apply on line.")) == []


def test_groups_are_read_longest_phrase_first():
    keys = [k for k, _, _ in find_groups("Small and marginal farmers and banks shall report.")]
    assert keys[0] == "small_farmer" and "farmer" not in keys and "bank" in keys


def test_scheme_audience_comes_from_how_often_the_document_names_a_group():
    texts = ["Farmers shall apply."] * 4 + ["Students may also read this."]
    assert scheme_audience(texts) == ["farmer"]


# --------------------------------------------------------------------------- #
# B + C. Matching and the four verdicts
# --------------------------------------------------------------------------- #


def test_direct_impact_needs_group_state_and_no_open_condition():
    a = assess(one(BENEFIT_RJ), FARMER_RJ, scheme_groups=["farmer"])
    assert a.verdict == "DIRECT_IMPACT" and "occupation=Farmer" in a.matched_facts and "state=Rajasthan" in a.matched_facts
    assert a.evidence_ids


def test_a_state_mismatch_is_no_demonstrated_impact_worded_carefully():
    impact = one(added("Eligible farmers in Nagaland shall be paid an additional instalment every year."))
    a = assess(impact, FARMER_RJ)
    assert a.verdict == "NO_DEMONSTRATED_IMPACT" and NO_DEMONSTRATED_WORDING in a.reason
    assert "no effect" not in a.reason.lower()


def test_an_occupation_mismatch_is_no_demonstrated_impact():
    assert assess(one(BENEFIT_RJ), STUDENT_PB).verdict == "NO_DEMONSTRATED_IMPACT"
    assert assess(one(BENEFIT_RJ), MSME_MH).verdict == "NO_DEMONSTRATED_IMPACT"


def test_a_missing_fact_is_unknown_never_false():
    a = assess(one(NRI), FARMER_RJ, scheme_groups=["farmer"])
    assert a.verdict == "POSSIBLE_IMPACT"
    keys = {m["key"] for m in a.missing_facts}
    assert {"nri_family", "owns_farmland"} <= keys       # occupation never implies land


def test_a_confirmed_fact_decides_an_exclusion_both_ways():
    excluded = Person(FARMER_RJ.profile, {"nri_family": "yes", "owns_farmland": "yes"})
    spared = Person(FARMER_RJ.profile, {"nri_family": "no", "owns_farmland": "yes"})
    assert assess(one(NRI), excluded).verdict == "DIRECT_IMPACT"
    no = assess(one(NRI), spared)
    assert no.verdict == "NO_DEMONSTRATED_IMPACT" and "nri_family=No (confirmed)" in no.matched_facts


def test_income_and_age_thresholds():
    income = one(added("Farmers whose annual family income does not exceed Rs. 2.5 lakh shall be paid a bonus."))
    base = {"primary_occupation": "Farmer"}
    assert assess(income, Person(base, {"family_income": "300000"})).verdict == "NO_DEMONSTRATED_IMPACT"
    assert assess(income, Person(base, {"family_income": "200000"})).verdict == "DIRECT_IMPACT"
    unknown = assess(income, Person(base, {}))
    assert unknown.verdict == "POSSIBLE_IMPACT" and unknown.missing_facts[0]["key"] == "family_income"
    age = one(added("Students aged between 18 to 25 years shall be eligible for the stipend."))
    young = Person({"primary_occupation": "Student", "age_group": "18–25"}, {})
    older = Person({"primary_occupation": "Student", "age_group": "26–40"}, {})
    assert assess(age, young).verdict == "DIRECT_IMPACT"
    assert assess(age, older).verdict == "NO_DEMONSTRATED_IMPACT"


def test_a_confirmed_value_outranks_a_contradicting_signup_range():
    age = one(added("Students aged between 18 to 25 years shall be eligible for the stipend."))
    person = Person({"primary_occupation": "Student", "age_group": "18–25"}, {"age": "30"})
    assert assess(age, person).verdict == "NO_DEMONSTRATED_IMPACT"


def test_an_intermediary_change_is_possible_and_says_through_whom():
    impact = one(added("State Governments shall upload the verified list on the portal every month."))
    a = assess(impact, FARMER_RJ, scheme_groups=["farmer"])
    assert a.verdict == "POSSIBLE_IMPACT" and a.path == "indirect" and "only through them" in a.reason


def test_a_table_row_naming_a_bank_is_not_an_indirect_impact():
    """Measured on the Lead Bank Scheme circular: district-to-bank table rows had
    become 'may affect you' for every farmer (53 alerts' worth)."""
    impact = one(added("Dhamtari Bank of Baroda 10. Durg Bank of Baroda 11. Gariaband State Bank of India"))
    a = assess(impact, FARMER_RJ, scheme_groups=["farmer"])
    assert a.verdict == "INSUFFICIENT_EVIDENCE" and a.path == "indirect"
    operative = one(added("Banks shall open a separate counter for loan applications every week."))
    via_bank = assess(operative, FARMER_RJ, scheme_groups=["farmer"])
    assert via_bank.verdict == "POSSIBLE_IMPACT" and via_bank.path == "indirect"


def test_beneficiaries_alone_never_make_a_direct_impact():
    impact = one(added("Beneficiaries shall be paid through their bank accounts."))
    assert assess(impact, FARMER_RJ, scheme_groups=["farmer"]).verdict == "POSSIBLE_IMPACT"


def test_unclear_wording_caps_the_verdict_at_possible():
    impact = one(modified("Farmers shall submit the form to the officer.",
                          "Farmers shall submit the form with the officer."))
    assert impact.tier == "needs_review"
    assert assess(impact, FARMER_RJ).verdict == "POSSIBLE_IMPACT"


def test_insufficient_evidence_for_an_uncertain_match_or_unverified_quote():
    uncertain = one(modified("Farmers can borrow up to Rs. 2 lakh.", "Farmers can borrow up to Rs. 5 lakh.",
                             ambiguous=True))
    assert assess(uncertain, FARMER_RJ).verdict == "INSUFFICIENT_EVIDENCE"
    broken = one(BENEFIT_RJ).model_copy(deep=True)
    for e in broken.evidence:
        e.verified = False
    assert assess(broken, FARMER_RJ).verdict == "INSUFFICIENT_EVIDENCE"
    nobody = one(added("The scheme will be reviewed after three years by an independent evaluation."))
    assert assess(nobody, FARMER_RJ).verdict in ("INSUFFICIENT_EVIDENCE", "NO_DEMONSTRATED_IMPACT")


def test_a_missing_occupation_is_asked_for_not_assumed():
    a = assess(one(BENEFIT_RJ), Person({"state": "Rajasthan"}, {}))
    assert a.verdict == "POSSIBLE_IMPACT" and a.missing_facts[0]["key"] == "primary_occupation"


def test_confirmed_values_never_reach_the_model_reason():
    income = one(added("Farmers whose annual family income does not exceed Rs. 2.5 lakh shall be paid a bonus."))
    a = assess(income, Person({"primary_occupation": "Farmer"}, {"family_income": "300000"}))
    assert "3,00,000" in " ".join(a.matched_facts)
    assert "3,00,000" not in a.model_reason


def test_the_inputs_hash_changes_with_the_profile():
    impact = one(NRI)
    assert assess(impact, FARMER_RJ).inputs_hash != assess(impact, Person(FARMER_RJ.profile, {"nri_family": "no"})).inputs_hash


# --------------------------------------------------------------------------- #
# D. The explainer
# --------------------------------------------------------------------------- #


class Scripted(BaseLLMProvider):
    name = "scripted"

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def complete(self, system_prompt, user_prompt, *, temperature=0.0, max_tokens=800, timeout_seconds=60.0):
        self.prompts.append(user_prompt)
        return LLMResult(text=self.replies.pop(0), model="scripted", provider="scripted")


def pairs_for(person, *items):
    return [(i, assess(i, person, scheme_groups=["farmer"])) for i in impacts_of(*items)]


def test_an_overclaim_is_sent_back_and_never_shown():
    pairs = pairs_for(FARMER_RJ, NRI)
    model = Scripted("You are excluded from the scheme [E1].",
                     "This new exclusion may affect you if a family member is an NRI [E1].")
    out = explain_impacts(pairs, model, first_name="Rohit", missing=[])
    assert out["status"] == "verified" and out["text"].startswith("Rohit, ")
    assert "excluded from the scheme" not in out["text"] and "claimed more" in model.prompts[1]
    assert out["markers"]["E1"]["page"] == 2


def test_an_invented_marker_or_figure_falls_back_to_rules():
    pairs = pairs_for(FARMER_RJ, NRI)
    out = explain_impacts(pairs, Scripted("You may get Rs. 9,999 [E7].", "Still Rs. 9,999 [E7]."), missing=[])
    assert out["status"] == "rules_fallback" and "9,999" not in out["text"] and "[E1]" in out["text"]
    assert explain_impacts(pairs, None, missing=[])["status"] == "rules"


def test_overclaims_allow_strong_words_only_for_direct_verdicts():
    pairs = pairs_for(Person(FARMER_RJ.profile, {"nri_family": "yes", "owns_farmland": "yes"}), NRI)
    chosen = pick_for_explanation(pairs)
    assert chosen[0][1].verdict == "DIRECT_IMPACT"
    assert overclaims("You are excluded under this new rule [E1].", chosen) == []


def test_model_labels_are_only_accepted_when_the_evidence_contains_them():
    impact = one(modified("The district committee will meet as required.", "The district committee will meet monthly."))
    model = Scripted('{"change_type": "PROCEDURAL", "direction": "INTRODUCED", "groups": ["astronauts", "committee"]}')
    labelled, usage = label_with_model(impact, model)
    assert usage["llm_calls"] == 1
    assert labelled.direction != "INTRODUCED"                 # introduced/removed are never the model's call
    assert not any(g.term == "astronauts" for g in labelled.affected_groups)


# --------------------------------------------------------------------------- #
# E. Service: freshness, invalidation, isolation
# --------------------------------------------------------------------------- #


class MemoryStore:
    ready = True

    def __init__(self):
        self.extracted: Dict[tuple, List[ChangeImpact]] = {}
        self.rows: Dict[tuple, tuple] = {}

    def impacts(self, b, c, v):
        return self.extracted.get((b, c, v), [])

    def save_impacts(self, impacts):
        for i in impacts:
            self.extracted.setdefault((i.base_version_id, i.compare_version_id, i.extractor_version), []).append(i)

    def assessments(self, contact, b, c):
        return {k[3]: v for k, v in self.rows.items() if k[:3] == (contact, b, c)}

    def save_assessments(self, contact, assessments):
        for a in assessments:
            self.rows[(contact, a.base_version_id, a.compare_version_id, a.row_id)] = (a, False)
        return len(assessments)


@pytest.fixture
def service(monkeypatch):
    from backend.app.impact import service as service_module

    items = [NRI, BENEFIT_RJ]
    table = build_change_table(items, base_version_id="VER-1", compare_version_id="VER-2",
                               base_document_id="DOC-1", compare_document_id="DOC-1")
    calls = {"compare": 0}

    def collect(*args, **kwargs):
        calls["compare"] += 1
        return table, {"version_id": "VER-1", "document_id": "DOC-1"}, {"version_id": "VER-2", "document_id": "DOC-1"}, [], items

    monkeypatch.setattr("backend.app.comparison.api.collect_comparison", collect)
    svc = service_module.ImpactService(None, comparison_service=None, store=MemoryStore())
    monkeypatch.setattr(svc, "_documents_of", lambda *ids: {"VER-1": "DOC-1", "VER-2": "DOC-1"})
    svc.calls = calls
    return svc


def test_extraction_is_cached_and_assessments_reused_until_the_profile_changes(service):
    impacts, first, meta = service.assess_pair("a@x.test", FARMER_RJ, "VER-1", "VER-2")
    assert meta["new_assessments"] == 2 and service.calls["compare"] == 1
    _, again, meta = service.assess_pair("a@x.test", FARMER_RJ, "VER-1", "VER-2")
    assert meta["reused_assessments"] == 2 and service.calls["compare"] == 1   # nothing recomputed
    changed = Person(FARMER_RJ.profile, {"nri_family": "no", "owns_farmland": "yes"})
    _, updated, meta = service.assess_pair("a@x.test", changed, "VER-1", "VER-2")
    assert meta["new_assessments"] >= 1                                         # stale verdict not reused
    nri = next(a for a in updated if a.row_id.startswith("ADD-9"))
    assert nri.verdict == "NO_DEMONSTRATED_IMPACT"


def test_another_accounts_policy_is_not_found(service):
    from backend.app.impact.service import ImpactNotFound

    with pytest.raises(ImpactNotFound):
        service.assess_pair("b@x.test", FARMER_RJ, "VER-1", "VER-2", hidden={"DOC-1"})


def test_accounts_never_share_assessments(service):
    service.assess_pair("a@x.test", FARMER_RJ, "VER-1", "VER-2")
    service.assess_pair("b@x.test", STUDENT_PB, "VER-1", "VER-2")
    a = {r.row_id: r.verdict for r, _ in service.store.assessments("a@x.test", "VER-1", "VER-2").values()}
    b = {r.row_id: r.verdict for r, _ in service.store.assessments("b@x.test", "VER-1", "VER-2").values()}
    assert a != b and set(b.values()) == {"NO_DEMONSTRATED_IMPACT"}


# --------------------------------------------------------------------------- #
# F. API
# --------------------------------------------------------------------------- #


def test_the_api_reports_another_accounts_pair_as_not_found(monkeypatch):
    from fastapi.testclient import TestClient

    from backend.app.api.main import create_app
    from backend.app.impact import api as impact_api
    from backend.app.impact.service import ImpactNotFound

    class Refusing:
        provider = None
        usage, timings = {}, {}

        def assess_pair(self, *a, **k):
            raise ImpactNotFound("No such version.")

    monkeypatch.setattr(impact_api, "build_service", lambda repository, with_model=True: Refusing())
    monkeypatch.setattr(impact_api, "hidden_document_ids", lambda contact, url=None: {"DOC-1"})
    client = TestClient(create_app())
    r = client.get("/api/impact", params={"base_version_id": "VER-1", "compare_version_id": "VER-2"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "VERSION_NOT_FOUND"
    assert client.get("/api/impact", params={"base_version_id": "DROP", "compare_version_id": "VER-2"}).status_code == 422
    assert client.get("/api/impact/facts").status_code == 401


# --------------------------------------------------------------------------- #
# G. Storage against real PostgreSQL
# --------------------------------------------------------------------------- #


@pytest.mark.integration
def test_compare_to_impact_to_stored_assessment_on_postgres(tmp_path):
    """End to end on the real database: a synthetic version pair is built,
    extracted, segmented and loaded; the real comparison runs; impacts are
    extracted and stored; assessments are stored per account, reused, kept
    apart, dismissed and invalidated."""
    from backend.app.comparison.service import ComparisonService
    from backend.app.db import engine as engine_module
    from backend.app.db.config import assert_is_test_url
    from backend.app.db.config import test_database_url as resolve
    from backend.app.db.loader import load_version_directory
    from backend.app.db.migrate import migrate
    from backend.app.impact.repository import ImpactStore
    from backend.app.impact.service import ImpactService
    from backend.tests.version_pair_builder import PAIRS, build_and_process

    url = resolve()
    if not url:
        pytest.skip("NIYAMSETU_TEST_DATABASE_URL is not set")
    assert_is_test_url(url)
    migrate(url)
    pair = PAIRS[0]                       # "30 days" -> "60 days", plus added/removed clauses
    built = build_and_process(pair, tmp_path / pair.name)
    ids = {side: load_version_directory(built["processed_dir"] / fp, url=url, raw_dir=built["raw_dir"]).version_public_id
           for side, fp in built["version_ids"].items()}
    base, compare = ids["base"], ids["compare"]
    run = uuid.uuid4().hex[:8]
    a, b = f"imp-a-{run}@example.test", f"imp-b-{run}@example.test"
    store = ImpactStore(url)
    service = ImpactService(url, ComparisonService(url), store=store)
    try:
        impacts, first, meta = service.assess_pair(a, FARMER_RJ, base, compare)
        assert impacts and meta["new_assessments"] == len(impacts)
        period = next(i for i in impacts if i.category == "Time periods")
        assert (period.change_type, period.direction) == ("DEADLINE", "EXTENDED")
        assert all(e.verified for e in period.evidence) and period.evidence[0].page_start == 1
        assert store.impacts(base, compare, period.extractor_version)        # extraction stored

        again = ImpactService(url, ComparisonService(url), store=store)
        _, _, meta = again.assess_pair(a, FARMER_RJ, base, compare)
        assert meta["cached"] and meta["reused_assessments"] == len(impacts)   # nothing recomputed

        assert store.assessments(b, base, compare) == {}                      # other accounts see nothing
        assert store.dismiss(a, base, compare, period.row_id)
        assert store.assessments(a, base, compare)[period.row_id][1] is True
        assert store.invalidate_user(a) == len(impacts)
        assert store.assessments(a, base, compare) == {}
    finally:
        with engine_module.transaction(url) as conn:
            conn.execute(text("DELETE FROM impact_assessments WHERE user_contact IN (:a, :b)"), {"a": a, "b": b})
            conn.execute(text("DELETE FROM change_impacts WHERE base_version_id=:x AND compare_version_id=:y"),
                         {"x": base, "y": compare})


# --------------------------------------------------------------------------- #
# H. The orchestrator: stages in order, evidence gate, graceful failure
# --------------------------------------------------------------------------- #

ROHIT = Person({"primary_occupation": "Farmer", "state": "Rajasthan", "district": "Jodhpur",
                "residence_area": "Rural", "age_group": "18–25"}, {})


def test_evidence_gate_downgrades_a_claim_whose_evidence_did_not_verify():
    from backend.app.impact.pipeline import evidence_gate

    impact = one(BENEFIT_RJ)
    a = assess(impact, ROHIT, scheme_groups=impact.scheme_groups)
    assert a.verdict in ("DIRECT_IMPACT", "POSSIBLE_IMPACT")
    kept, stats = evidence_gate([(impact, a)])
    assert kept[0].verdict == a.verdict and stats["downgraded"] == 0

    broken = impact.model_copy(update={"evidence": [e.model_copy(update={"verified": False}) for e in impact.evidence]})
    gated, stats = evidence_gate([(broken, a)])
    assert gated[0].verdict == "INSUFFICIENT_EVIDENCE" and stats["downgraded"] == 1
    assert gated[0].evidence_ids == [] and "could not be verified" in gated[0].reason


def test_the_orchestrator_runs_every_stage_in_order_and_explains_last():
    from backend.app.impact.pipeline import evidence_gate, run_pipeline

    impacts = impacts_of(BENEFIT_RJ, NRI)

    class Service:
        provider = None
        usage = {"llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
        timings = {"extract_ms": 3.0, "assess_ms": 1.0, "evidence_ms": 0.1}

        def assess_pair(self, contact, person, base, compare, hidden=frozenset()):
            out, gate = evidence_gate([(i, assess(i, person, scheme_groups=i.scheme_groups)) for i in impacts])
            return impacts, out, {"cached": False, "evidence_check": gate}

    _, assessments, _, explanation, trace = run_pipeline(Service(), "", ROHIT, "VER-1", "VER-2", explain=True,
                                                         first_name="Rohit")
    assert [s.name for s in trace.stages] == ["comparison+change_intelligence+affected_groups", "personal_impact",
                                              "evidence_check", "explanation"]
    assert trace.stages[1].detail["decided_by"] == "rules"
    assert trace.stages[2].detail["changes"] == 2
    assert explanation["status"] == "rules" and explanation["text"].startswith("Rohit, ")
    assert trace.model_calls == 0                                       # no provider, no model call
    # The NRI exclusion needs a fact Rohit has not given: possible, never direct.
    nri = next(a for i, a in zip(impacts, assessments) if "Non-resident" in (i.evidence[0].quote if i.evidence else ""))
    assert nri.verdict != "DIRECT_IMPACT"


def test_a_failed_explanation_leaves_the_verdicts_standing(monkeypatch):
    from backend.app.impact import pipeline

    impacts = impacts_of(BENEFIT_RJ)

    class Service:
        provider = object()
        usage = {"llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
        timings = {}

        def assess_pair(self, *a, **k):
            return impacts, [assess(impacts[0], ROHIT, scheme_groups=impacts[0].scheme_groups)], {}

    def boom(*a, **k):
        raise RuntimeError("model down")

    monkeypatch.setattr(pipeline, "explain_impacts", boom)
    _, assessments, _, explanation, trace = pipeline.run_pipeline(Service(), "", ROHIT, "V", "W", explain=True)
    assert explanation is None and trace.stages[-1].status == "failed"
    assert assessments[0].verdict in ("DIRECT_IMPACT", "POSSIBLE_IMPACT")
