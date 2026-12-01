"""The change table, its verifier and explainer, and the Policy Watch workflow."""

from __future__ import annotations

from dataclasses import dataclass

from backend.app.comparison.change_table import (
    build_change_table,
    explain_changes,
    verify_row,
)
from backend.app.comparison.explain import word_diff
from rag_module.generation.providers import BaseLLMProvider
from backend.app.watch.agents import AGENTS, WatchJob, WatchTools, run_watch


def side(clause_id, text, page=1, resolved=True, heading=None):
    return {"clause_id": clause_id, "text": text, "heading": heading, "page_start": page,
            "page_end": page, "evidence": {"status": "resolved" if resolved else "mismatch"}}


def modified(old, new, n=1, **extra):
    return {"change_id": f"MOD-{n}", "change_type": "modified", "ambiguous": False,
            "confidence": "high", "old": side(f"CLS-1{n}", old, **extra),
            "new": side(f"CLS-2{n}", new), "word_diff": word_diff(old, new)}


def one_sided(kind, text, n=9):
    key = "new" if kind == "added" else "old"
    item = {"change_id": f"{kind}-{n}", "change_type": kind, "old": None, "new": None}
    item[key] = side(f"CLS-{n}", text)
    return item


def table(items, profile=None):
    return build_change_table(items, base_version_id="VER-1", compare_version_id="VER-2",
                              base_document_id="DOC-1", compare_document_id="DOC-1", profile=profile)


OLD = "Banks shall lend 10 per cent of the target to farmers, up to Rs. 2 lakh, within 30 days."
NEW = "Banks shall lend 75% of the target to farmers, up to Rs. 5 lakh, within 15 days."


def test_each_kind_of_change_gets_its_own_row_with_before_and_after():
    rows = {r["category"]: r for r in table([modified(OLD, NEW)])["rows"]}
    assert rows["Money"]["before"] == "Rs. 2 lakh" and rows["Money"]["after"] == "Rs. 5 lakh"
    assert "10 per cent" in rows["Percentages and limits"]["before"]
    assert rows["Percentages and limits"]["after"] == "75%"
    assert rows["Time periods"]["after"] == "15 days"
    assert all(r["verified"] for r in rows.values())
    assert rows["Money"]["new_source"]["clause_id"] == "CLS-21"


def test_pdf_spacing_is_not_a_change():
    result = table([modified("The majori ty of a ll banks", "The majority of all banks")])
    assert result["rows"] == [] and result["hidden"]["spacing_only"] == 1


def test_headings_are_set_aside_but_a_changed_number_never_is():
    quiet = table([modified("PART II", "PART II. HIGHER EDUCATION")])
    assert quiet["rows"] == [] and quiet["hidden"]["headings"] == 1
    loud = table([modified("Limit 40", "Limit 75")])
    assert [r["category"] for r in loud["rows"]] == ["Numbers"]


def test_a_row_without_resolved_page_evidence_is_rejected():
    result = table([modified(OLD, NEW, resolved=False)])
    assert result["rows"] == [] and result["rejected"]
    assert "did not resolve" in result["rejected"][0]["problems"][0]


def test_the_verifier_rejects_a_value_that_is_not_in_the_text():
    row = {"before_values": ["Rs. 9 lakh"], "after_values": [], "old_source": None, "new_source": None}
    assert "not in the older clause" in verify_row(row, OLD, NEW)[0]


def test_new_and_removed_provisions():
    result = table([one_sided("added", "Every bank shall publish the list of branches every year."),
                    one_sided("removed", "The district committee must meet every quarter to review.", n=8)])
    assert {r["category"] for r in result["rows"]} == {"New provision", "Removed provision"}


def test_relevance_never_turns_a_mention_into_a_verdict():
    farmer = {"primary_occupation": "Farmer", "state": "Rajasthan"}
    row = table([modified(OLD, NEW)], profile=farmer)["rows"][0]
    # Names farmers but no state: "may be relevant", never "directly relevant".
    assert row["relevance"]["level"] == "possible" and "May be relevant" in row["relevance"]["reason"]
    assert table([modified(OLD, NEW)])["rows"][0]["relevance"]["level"] == "cannot_determine"


def test_relevance_uses_the_state_and_who_the_passage_addresses():
    from backend.app.comparison.change_table import relevance

    farmer = {"primary_occupation": "Farmer", "state": "Rajasthan"}
    other_state = relevance("", "For identification of farmers in Nagaland the committee approved", farmer)
    assert other_state["level"] == "not_specific" and "Nagaland" in other_state["reason"]
    assert relevance("", "Farmers in Rajasthan will receive the amount.", farmer)["level"] == "direct"
    conditional = relevance("", "Farmers in Rajasthan who are NRIs shall be excluded.", farmer)
    assert conditional["level"] == "possible"
    assert relevance("", "States/UTs shall upload the data on the portal.", farmer)["level"] == "indirect"
    no_state = relevance("", "Farmers in Assam get an extension.", {"primary_occupation": "Farmer"})
    assert no_state["level"] == "cannot_determine" and "state" in no_state["reason"]


def test_minor_wording_is_set_apart_from_policy_changes():
    from backend.app.comparison.change_table import classify_row

    def row(category, before, after, topic="Section 9", **kw):
        return {"category": category, "before": before, "after": after, "topic": topic, **kw}

    assert classify_row(row("Wording", "(http://pmkisan.nic.in)", "(http://pmkisan.gov.in)"))["tier"] == "minor"
    assert classify_row(row("Wording", "self declaration", "self-declaration"))["tier"] == "minor"
    assert classify_row(row("Wording", "own", "owns"))["tier"] == "minor"
    assert classify_row(row("Wording", "may", "shall not"))["tier"] == "needs_review"
    assert classify_row(row("New provision", "no matching passage", "NRIs are excluded"))["tier"] == "important"
    dated = classify_row(row("Dates", "31.3.2020", "31.3.2021", before_context="Assam and Meghalaya till 31.3.2020"))
    assert dated["tier"] == "important" and dated["headline"] == "Date changed from 31.3.2020 to 31.3.2021"
    assert dated["states"] == ["Assam", "Meghalaya"]
    header = classify_row(row("Dates", "21.6.2019", "29.03.2020", topic="OPERATIONAL GUIDELINES"))
    assert header["tier"] == "administrative"
    assert classify_row(row("Who is responsible", "A", "B"))["tier"] == "administrative"
    assert classify_row(row("Numbers", "2", "5", uncertain_match=True))["tier"] == "needs_review"


def test_editorial_edits_are_minor_but_real_changes_are_not():
    """Seen in the PM-KISAN 2019 -> 2020 pair: these were surfacing as 'may affect you'."""
    from backend.app.comparison.change_table import _noise_only

    editorial = [("its … units", "their … units,"), ("This", "The"),
                 ("farmers … PFMS … farmers", "farmer’s … Public Financial Management System (PFMS) … farmers’"),
                 ("State/UT … Government … beneficiary", "State … / UT Governments … beneficiaries"),
                 ("(http://pmkisan.nic.in)", "(http://pmkisan.gov.in)"), ("own", "owns")]
    real = [("may", "shall not"), ("Rs. 2 lakh", "Rs. 5 lakh"),
            ("Ministry of Land Resources", "Ministry of Rural Development"),
            ("Following Farmer Attributes need to be entered:", "not in this passage")]
    assert all(_noise_only(a, b) for a, b in editorial)
    assert not any(_noise_only(a, b) for a, b in real)


def test_chronology_uses_printed_dates_and_never_upload_order():
    from backend.app.comparison.chronology import chronology

    pages = {"A": "OPERATIONAL GUIDELINES (REVISED AS ON 21.6.2019)",
             "B": "OPERATIONAL GUIDELINES (REVISED AS ON 29.03.2020)"}
    ok = chronology({"version_id": "A"}, {"version_id": "B"}, page_reader=pages.get)
    assert ok["status"] == "confirmed_by_text" and "21.6.2019" in ok["message"]
    swapped = chronology({"version_id": "B"}, {"version_id": "A"}, page_reader=pages.get)
    assert swapped["status"] == "reversed"
    unknown = chronology({"version_id": "X"}, {"version_id": "Y"}, page_reader=lambda v: "No dates here.")
    assert unknown["status"] == "unknown" and "order selected" in unknown["message"]
    clash = chronology({"version_id": "A", "publication_date": "2021-01-01"},
                       {"version_id": "B", "publication_date": "2020-01-01"}, page_reader=pages.get)
    assert clash["status"] == "conflict"


def test_a_date_that_only_moved_is_not_reported_as_removed():
    items = [modified("Circular list item dated 02.11.87 is consolidated here.",
                      "Circular list item is consolidated here."),
             {"change_id": "U", "change_type": "unchanged", "old": None,
              "new": side("CLS-5", "Annexure: circular of 02.11.87 on priority sector.")}]
    result = table(items)
    assert result["rows"] == [] and result["hidden"]["moved"] == 1


def test_a_vanished_time_limit_is_reported_even_if_the_phrase_recurs():
    items = [modified("Banks must reply within 30 days of the request.",
                      "Banks must reply to the request."),
             {"change_id": "U", "change_type": "unchanged", "old": None,
              "new": side("CLS-5", "Returns are due within 30 days.")}]
    assert [r["category"] for r in table(items)["rows"]] == ["Time periods"]


def test_moved_and_unreadable_passages_are_set_aside_and_counted():
    passage = "Credit facilities to Minority Communities in identified concentration districts."
    items = [one_sided("added", "15.06.94 " + passage),
             {"change_id": "U", "change_type": "unchanged", "old": side("CLS-4", "23 " + passage),
              "new": None},
             one_sided("added", "\u092d\u093e\u0930\u0924\ufffd\u092f \u0930\ufffd\u091c\u0935\u0930\ufffd RESERVE", n=8)]
    result = table(items)
    assert result["rows"] == []
    assert result["hidden"]["moved"] == 1 and result["hidden"]["unreadable"] == 1


def test_a_value_found_elsewhere_is_marked_and_kept_from_the_summary():
    items = [modified("To the Chairman, All Scheduled Commercial Banks. Please comply.",
                      "Please comply."),
             one_sided("added", "To the Chairman, All Scheduled Commercial Banks, a letterhead block."),
             modified(OLD, NEW, n=3)]
    rows = table(items)["rows"]
    doubtful = next(r for r in rows if r["category"] == "Who is responsible")
    assert doubtful["found_elsewhere"] and doubtful["after"] == "not in this passage (found elsewhere)"
    assert rows[-1] is doubtful, "doubtful rows go last"
    model = ScriptedModel("- ok")
    explain_changes(rows, model)
    assert "Who is responsible" not in model.prompts[0]


def test_a_year_split_by_extraction_is_still_read():
    result = table([modified("Instructions up to June 30, 201 8 and no later.",
                             "Instructions up to June 30, 2019 and no later.")])
    row = next(r for r in result["rows"] if r["category"] == "Dates")
    assert row["before"] == "June 30, 2018" and row["after"] == "June 30, 2019" and row["verified"]


# ------------------------------------------------------------------ explainer

@dataclass
class Reply:
    text: str
    model: str = "fake-model"


class ScriptedModel(BaseLLMProvider):
    """A real provider subclass, so a wrong method name fails these tests."""

    name = "scripted"
    model = "fake-model"

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def is_available(self):
        return True

    def complete(self, system_prompt, user_prompt, *, temperature=0.0, max_tokens=800,
                 timeout_seconds=60.0):
        prompt = user_prompt
        self.prompts.append(prompt)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Reply(reply)


ROWS = table([modified(OLD, NEW)])["rows"]


def test_a_date_is_not_called_a_deadline_unless_the_table_says_so():
    """Seen live: "the deadline moved" for a date the documents never called a deadline."""
    model = ScriptedModel("- The deadline was extended from 30 days to 15 days.",
                          "- The period changed from 30 days to 15 days.")
    result = explain_changes(ROWS, model)
    assert result["status"] == "verified" and result["attempts"] == 2
    assert "deadline" in model.prompts[1] and "deadline" not in result["text"]


def test_minor_wording_is_counted_not_explained():
    rows = [dict(ROWS[0]), {**ROWS[0], "row_id": "m", "tier": "minor", "category": "Wording",
                            "before": "self declaration", "after": "self-declaration"}]
    model = ScriptedModel("- The limit rose from Rs. 2 lakh to Rs. 5 lakh.")
    result = explain_changes(rows, model)
    assert result["minor_count"] == 1 and "self-declaration" not in model.prompts[0]


def test_a_faithful_summary_passes_first_time():
    result = explain_changes(ROWS, ScriptedModel("- The limit rose from Rs. 2 lakh to Rs. 5 lakh."))
    assert result["status"] == "verified" and result["attempts"] == 1


def test_an_invented_figure_is_sent_back_and_the_rewrite_accepted():
    model = ScriptedModel("- The limit is now Rs. 9 lakh.", "- The limit is now Rs. 5 lakh.")
    result = explain_changes(ROWS, model)
    assert result["status"] == "verified" and result["attempts"] == 2
    assert result["rejected_figures"] == ["9"]
    assert "not in the table: 9" in model.prompts[1]


def test_a_summary_that_keeps_inventing_is_trimmed():
    model = ScriptedModel("- Now Rs. 5 lakh.\n- Benefits 9 million people.",
                          "- Now Rs. 5 lakh.\n- Benefits 9 million people.")
    result = explain_changes(ROWS, model)
    assert result["status"] == "trimmed" and "9 million" not in result["text"]


def test_the_model_is_given_only_what_differs():
    old = "The circular is on the website. Reply within 30 days."
    new = "The circular is on the website. Reply within 15 days."
    model = ScriptedModel("- The reply period changed.")
    explain_changes(table([modified(old, new)])["rows"], model)
    assert "30 days" in model.prompts[0] and "15 days" in model.prompts[0]
    assert "website" not in model.prompts[0].split("older =", 1)[1]


def test_no_model_means_no_summary_not_an_error():
    assert explain_changes(ROWS, ScriptedModel(RuntimeError("down")))["status"] == "unavailable"


# ------------------------------------------------------------------ workflow

class World:
    def __init__(self, **overrides):
        self.alerts, self.records, self.ingested = [], [], []
        self.followers = ["farmer@x.in", "student@x.in"]
        self.items = [modified(OLD, NEW)]
        self.stored = {"status": "loaded", "version_id": "VER-2", "document_id": "DOC-1", "page_count": 3}
        self.__dict__.update(overrides)

    def tools(self, provider=None):
        profiles = {"farmer@x.in": {"primary_occupation": "Farmer"},
                    "student@x.in": {"primary_occupation": "Student"}}

        def ingest(document_id, job, content):
            self.ingested.append(document_id)
            return self.stored

        def alert(contact, document_id, old, new, headline, body):
            if any(a[:3] == (contact, old, new) for a in self.alerts):
                return False
            self.alerts.append((contact, old, new, headline, body))
            return True

        return WatchTools(
            describe=lambda d: {"title": "Credit circular", "source_url": None,
                                "versions": [{"version_id": "VER-1", "checksum": "0" * 64}]},
            fetch=lambda u: b"%PDF fetched",
            ingest=ingest,
            compare=lambda a, b: {"items": self.items,
                                  "summary": {"counts": {"modified": len(self.items)}}},
            followers=lambda d: self.followers,
            profile_of=lambda c: profiles.get(c, {}),
            alert=alert,
            record=lambda steps, status, result: self.records.append((len(steps), status)),
            provider=provider,
        )


def job(content=b"%PDF new", **kw):
    return WatchJob(contact="farmer@x.in", document_id="DOC-1", trigger="upload", content=content, **kw)


def test_a_new_issue_triggers_a_checked_alert_through_every_agent():
    world = World()
    outcome = run_watch(job(), world.tools(ScriptedModel("- The limit is now Rs. 5 lakh.")))
    assert outcome["status"] == "changed"
    assert [s["agent"] for s in outcome["steps"]] == list(AGENTS)
    assert len(world.alerts) == 2
    by_contact = {a[0]: a[4] for a in world.alerts}
    assert by_contact["farmer@x.in"]["mentions_you"] > 0
    assert by_contact["student@x.in"]["mentions_you"] == 0
    assert by_contact["farmer@x.in"]["summary_status"] == "verified"
    assert world.records[-1] == (len(AGENTS), "changed")
    assert len(world.records) > 7, "the trace is written while the run happens"


def test_an_identical_file_stops_at_the_watcher():
    import hashlib

    content = b"%PDF same"
    world = World()
    tools = world.tools()
    tools.describe = lambda d: {"title": "t", "versions": [
        {"version_id": "VER-1", "checksum": hashlib.sha256(content).hexdigest()}]}
    outcome = run_watch(job(content), tools)
    assert outcome["status"] == "no_change" and len(outcome["steps"]) == 1
    assert not world.ingested and not world.alerts


def test_spacing_only_differences_raise_no_alert():
    world = World(items=[modified("a ll banks", "all banks")])
    outcome = run_watch(job(), world.tools())
    assert outcome["status"] == "no_change" and not world.alerts


def test_without_a_model_the_alert_still_goes_out():
    world = World()
    outcome = run_watch(job(), world.tools())
    explainer = next(s for s in outcome["steps"] if s["agent"] == "Explainer")
    assert explainer["status"] == "skipped" and len(world.alerts) == 2


def test_a_file_belonging_to_another_document_is_not_attached():
    world = World(stored={"status": "loaded", "version_id": "VER-9", "document_id": "DOC-7"})
    outcome = run_watch(job(), world.tools())
    assert outcome["status"] == "failed" and not world.alerts


def test_a_failure_is_shown_without_internal_detail():
    world = World()
    tools = world.tools()
    tools.compare = lambda a, b: (_ for _ in ()).throw(RuntimeError("password=hunter2"))
    outcome = run_watch(job(), tools)
    assert outcome["status"] == "failed"
    assert "hunter2" not in str(outcome)


def test_a_source_check_needs_an_official_address():
    outcome = run_watch(job(content=None), World().tools())
    assert outcome["status"] == "failed" and "official source" in outcome["result"]["error"]


def test_with_the_impact_engine_followers_hear_why_and_holders_only_when_it_concerns_them():
    """Policy Watch reassesses every account that can see the policy. A holder
    who does not follow it is alerted only for an evidence-backed relationship."""
    from types import SimpleNamespace

    world = World(followers=["student@x.in"])
    impact = SimpleNamespace(row_id="R1", headline="An amount changed", tier="important",
                             affected_groups=[SimpleNamespace(label="Farmers", role="direct")])
    verdicts = {"farmer@x.in": "POSSIBLE_IMPACT", "student@x.in": "NO_DEMONSTRATED_IMPACT",
                "trader@x.in": "NO_DEMONSTRATED_IMPACT"}
    tools = world.tools()
    tools.impacts = lambda old, new: [impact]
    tools.assess = lambda contact, old, new: [SimpleNamespace(row_id="R1", verdict=verdicts[contact],
                                                               reason="It concerns farmers.")]
    tools.owners = lambda document_id: ["farmer@x.in", "trader@x.in", "student@x.in"]
    outcome = run_watch(job(), tools)
    assert outcome["status"] == "changed"
    told = {a[0]: a[4] for a in world.alerts}
    assert set(told) == {"student@x.in", "farmer@x.in"}       # the trader is neither following nor concerned
    assert told["farmer@x.in"]["impact"]["relevant"][0]["verdict"] == "POSSIBLE_IMPACT"
    assert told["farmer@x.in"]["surfaced_because"].startswith("a change may concern")
    assert told["student@x.in"]["mentions_you"] == 0 and told["student@x.in"]["surfaced_because"] == "you follow this policy"
    assert "may concern you" in [a[3] for a in world.alerts if a[0] == "farmer@x.in"][0]


def test_a_new_issue_with_only_wording_changes_alerts_nobody():
    """Spelling, capitalisation or a web address is stored and comparable, never an alert."""
    world = World(items=[modified("Visit (http://pmkisan.nic.in) for the farmer list.",
                                  "Visit (http://pmkisan.gov.in) for the farmer list.")])
    outcome = run_watch(job(), world.tools())
    assert outcome["status"] == "no_change"
    assert outcome["result"]["reason"] in ("only wording or formatting changed", "no substantive change")
    assert world.alerts == []


def test_my_policies_relevance_hint_and_check_interval(monkeypatch):
    from backend.app.watch.api import _interval_hours, _why_relevant

    farmer = {"primary_occupation": "Farmer"}
    assert _why_relevant("Operational guidelines for farmers", farmer) == "About farmers, like you"
    assert _why_relevant("Operational guidelines for farmers", {"primary_occupation": "Student"}) is None
    assert _why_relevant("Lead Bank Scheme", farmer) is None           # a bank is not the reader's group
    assert _why_relevant("Anything", {}) is None
    monkeypatch.delenv("NIYAMSETU_WATCH_INTERVAL_HOURS", raising=False)
    assert _interval_hours() == 0.0                                   # Watch is off by default (not citizen-facing)
    monkeypatch.setenv("NIYAMSETU_WATCH_INTERVAL_HOURS", "24")
    assert _interval_hours() == 24.0                                  # and can be switched back on
