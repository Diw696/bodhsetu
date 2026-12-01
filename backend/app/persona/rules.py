"""Eligibility, decided by rules. No model is involved in any verdict.

Every condition carries a **verbatim quote** from the scheme's own document and
the page it is on. ``backend/tests/test_persona.py`` checks each quote against
the PDF, so a rule cannot drift from its source unnoticed.

What a verdict means
--------------------
* ``not_eligible``  -- at least one condition is definitely not met.
* ``needs_info``    -- nothing fails, but a condition cannot be decided yet.
* ``meets_checked`` -- every condition *checked here* is met. This is never
  "you are eligible": each scheme lists what these rules cannot check, and the
  document has an "as of" date because schemes change.

A value that is only known as a range (the signup age group "18–25") decides a
condition only when the whole range falls on one side of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from backend.app.persona.facts import FACTS, describe_fact

__all__ = ["Rule", "Scheme", "SCHEMES", "Known", "known_values", "evaluate", "evaluate_all", "schemes_named_in"]

MET, NOT_MET, UNKNOWN = "met", "not_met", "unknown"


@dataclass(frozen=True)
class Known:
    """What is known about one fact: an exact value or a numeric range."""

    value: Optional[str] = None
    low: Optional[float] = None
    high: Optional[float] = None
    origin: str = "you told us"

    def display(self, key: str) -> str:
        if self.value is not None:
            return describe_fact(key, self.value)
        if self.high is None:
            return f"{self.low:g} or more"
        if self.low is None:
            return f"{self.high:g} or less"
        return f"between {self.low:g} and {self.high:g}"


Test = Callable[[Known], str]


def _span(known: Known) -> Tuple[float, float]:
    if known.value is not None:
        number = float(known.value)
        return number, number
    return (known.low if known.low is not None else float("-inf"),
            known.high if known.high is not None else float("inf"))


def at_most(limit: float) -> Test:
    def test(known: Known) -> str:
        low, high = _span(known)
        return MET if high <= limit else NOT_MET if low > limit else UNKNOWN
    return test


def below(limit: float) -> Test:
    def test(known: Known) -> str:
        low, high = _span(known)
        return MET if high < limit else NOT_MET if low >= limit else UNKNOWN
    return test


def above(limit: float) -> Test:
    def test(known: Known) -> str:
        low, high = _span(known)
        return MET if low > limit else NOT_MET if high <= limit else UNKNOWN
    return test


def between(first: float, last: float) -> Test:
    def test(known: Known) -> str:
        low, high = _span(known)
        if first <= low and high <= last:
            return MET
        return NOT_MET if high < first or low > last else UNKNOWN
    return test


def is_(wanted: str) -> Test:
    return lambda known: MET if known.value == wanted else NOT_MET


def is_not(unwanted: str) -> Test:
    return lambda known: NOT_MET if known.value == unwanted else MET


def every_member_within(limit: float) -> Test:
    """PM Internship bars a family where *any one* member earns over the limit.

    A family total within the limit proves every member is within it. A total
    above it proves nothing about any single member.
    """
    def test(known: Known) -> str:
        _, high = _span(known)
        return MET if high <= limit else UNKNOWN
    return test


@dataclass(frozen=True)
class Rule:
    id: str
    label: str
    fact: str
    test: Test
    quote: str
    page: int
    #: Shown when the verdict needs a human caveat.
    caveat: str = ""


@dataclass(frozen=True)
class Scheme:
    id: str                 # the registry id in rag_module/external/registry.py
    short: str
    title: str
    as_of: str
    url: str
    audiences: Tuple[str, ...]
    keywords: Tuple[str, ...]
    rules: Tuple[Rule, ...]
    unchecked: Tuple[str, ...]


SCHEMES: Tuple[Scheme, ...] = (
    Scheme(
        id="pm-usp-csss-guidelines",
        short="PM-USP scholarship",
        title="PM-USP Central Sector Scheme of Scholarship for College and University Students",
        as_of="Applicable for academic year 2022-23 onwards",
        url="https://scholarships.gov.in/public/schemeGuidelines/CSSS_GUIDLINES_06022024.pdf",
        audiences=("student",),
        keywords=("pm-usp", "pm usp", "pmusp", "scholarship", "csss"),
        rules=(
            Rule("percentile", "Above the 80th percentile in Class 12", "class12_percentile", above(80),
                 "Students who are above 80 th percentile of successful candidates", 1),
            Rule("regular", "A regular course, not distance or diploma", "study_mode", is_("regular"),
                 "Pursuing regular degree courses and not correspondence or distance mode or pursuing Diploma courses", 2),
            Rule("income", "Family income up to ₹4.5 lakh a year", "family_income", at_most(450_000),
                 "Students with gross parental/family income upto Rs. 4.5 lakh per annum", 2),
            Rule("no_other", "No other scholarship or fee waiver", "other_scholarship", is_("no"),
                 "Not availing benefit of any other scholarship schemes", 2),
        ),
        unchecked=(
            "Your college and course must be recognised by AICTE or the relevant regulator.",
            "Scholarships are limited in number and awarded on merit.",
            "Renewal needs 50% marks and 75% attendance each year.",
        ),
    ),
    Scheme(
        id="pib-pm-internship",
        short="PM Internship",
        title="Prime Minister's Internship Scheme (pilot)",
        as_of="PIB backgrounder, 12 October 2024 (pilot project). The scheme may have changed since.",
        url="https://static.pib.gov.in/WriteReadData/specificdocs/documents/2024/oct/doc20241012415201.pdf",
        audiences=("student", "job_seeker"),
        keywords=("internship", "intern", "pmis"),
        rules=(
            Rule("age", "Aged 21 to 24", "age", between(21, 24),
                 "youth aged 21 to 24 years", 2),
            Rule("no_job", "Not employed full-time", "full_time_job", is_("no"),
                 "not employed full-time or engaged in full-time education", 2),
            Rule("no_study", "Not in full-time education", "full_time_study", is_("no"),
                 "not employed full-time or engaged in full-time education", 2),
            Rule("no_masters", "No master's or higher degree", "qualification", is_not("postgraduate"),
                 "MBA, or any master’s or higher degree", 2),
            Rule("not_premier", "Not a graduate of IIT, IIM, NLU, IISER, NID or IIIT", "premier_institute", is_("no"),
                 "Graduates from IITs, IIMs, National Law Universities, IISER, NIDs, and IIITs", 2),
            Rule("income", "No family member earned over ₹8 lakh in FY 2023-24", "family_income",
                 every_member_within(800_000),
                 "income of any of the family members of the candidate exceeds Rs 8 Lakh", 2,
                 caveat="The limit applies to each family member separately, not to the total."),
            Rule("no_govt", "No family member is a permanent government employee", "family_govt_job", is_("no"),
                 "Family members of permanent or regular government employees", 2),
        ),
        unchecked=(
            "You must be an Indian national with a qualifying school, ITI, diploma or degree.",
            "You must not be in another government apprenticeship, internship or training scheme.",
        ),
    ),
    Scheme(
        id="pm-kisan-guidelines",
        short="PM-KISAN",
        title="PM-KISAN Scheme Operational Guidelines",
        as_of="Revised as on 21.6.2019, copy retrieved 18 November 2026. A later revision exists; "
              "check pmkisan.gov.in.",
        url="https://fw.pmkisan.gov.in/Documents/Revised%20Operational%20Guidelines%20-%20PM-Kisan%20Scheme.pdf",
        audiences=("farmer",),
        keywords=("pm-kisan", "pm kisan", "pmkisan", "kisan samman"),
        rules=(
            Rule("land", "Your family owns cultivable land", "owns_farmland", is_("yes"),
                 "a family comprising of husband, wife and minor children who own cultivable land", 2),
            Rule("no_tax", "No one paid income tax last assessment year", "pays_income_tax", is_("no"),
                 "All Persons who paid Income Tax in last assessment year", 3),
            Rule("no_govt", "No serving or retired government employee in the family", "family_govt_job", is_("no"),
                 "All serving or retired officers and employees of Central/ State Government", 2,
                 caveat="Multi Tasking Staff, Class IV and Group D employees are not excluded."),
            Rule("pension", "No family pension of ₹10,000 or more a month", "monthly_pension", below(10_000),
                 "pensioners whose monthly pension is Rs.10,000/-or more", 3,
                 caveat="Multi Tasking Staff, Class IV and Group D pensioners are not excluded."),
            Rule("no_professional", "No practising registered professional", "registered_professional", is_("no"),
                 "Professionals like Doctors, Engineers, Lawyers, Chartered Accountants", 3),
        ),
        unchecked=(
            "Your name must be in the land records (rules differ in the North-East and Jharkhand).",
            "Land acquired after 1 February 2019 other than by inheritance does not count.",
            "Holders of constitutional and elected posts, and institutional landholders, are excluded.",
        ),
    ),
)

#: Signup choices that are ranges. "Prefer not to say" is simply absent.
_AGE_GROUPS = {"under 18": (None, 17), "18–25": (18, 25), "26–40": (26, 40),
               "41–60": (41, 60), "above 60": (61, None)}


def known_values(confirmed: Mapping[str, str], profile: Optional[Mapping[str, str]] = None) -> Dict[str, Known]:
    """Confirmed facts, plus what the signup profile says without guessing.

    The signup "annual income" is not used: it does not say whether it is the
    person's income or the family's, and the rules are about the family's.
    """
    known: Dict[str, Known] = {}
    profile = profile or {}
    group = str(profile.get("age_group") or "").strip().lower().replace("-", "–")
    if group in _AGE_GROUPS:
        low, high = _AGE_GROUPS[group]
        known["age"] = Known(low=low, high=high, origin="your signup age group")
    if str(profile.get("highest_education") or "").lower().startswith("postgraduate"):
        known["qualification"] = Known("postgraduate", origin="your signup profile")
    for key, value in confirmed.items():
        if key in FACTS:
            known[key] = Known(str(value))
    return known


def evaluate(scheme: Scheme, known: Mapping[str, Known]) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    for rule in scheme.rules:
        fact = known.get(rule.fact)
        outcome = rule.test(fact) if fact is not None else UNKNOWN
        checks.append({
            "rule_id": rule.id, "label": rule.label, "outcome": outcome,
            "fact_key": rule.fact,
            "your_value": fact.display(rule.fact) if fact else None,
            "value_from": fact.origin if fact else None,
            "ask": FACTS[rule.fact].question if outcome == UNKNOWN else None,
            "quote": rule.quote, "page": rule.page, "caveat": rule.caveat,
        })
    failed = [c for c in checks if c["outcome"] == NOT_MET]
    open_ = [c for c in checks if c["outcome"] == UNKNOWN]
    status = "not_eligible" if failed else "needs_info" if open_ else "meets_checked"
    if failed:
        summary = f"Not eligible: {failed[0]['label'].lower()} is not met."
    elif open_:
        summary = (f"{len(checks) - len(open_)} of {len(checks)} conditions met so far; "
                   f"{len(open_)} still to check.")
    else:
        summary = f"You meet all {len(checks)} conditions checked here. Confirm the remaining points before applying."
    questions: List[Dict[str, Any]] = []
    if not failed:
        for check in open_:
            spec = FACTS[check["fact_key"]]
            if all(q["fact_key"] != spec.key for q in questions):
                questions.append({"fact_key": spec.key, "question": spec.question,
                                  "kind": spec.kind, "choices": list(spec.choices)})
    return {"scheme_id": scheme.id, "short": scheme.short, "title": scheme.title,
            "as_of": scheme.as_of, "url": scheme.url, "status": status, "summary": summary,
            "checks": checks, "questions": questions, "unchecked": list(scheme.unchecked)}


def evaluate_all(known: Mapping[str, Known], occupation: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every scheme, those meant for this occupation first."""
    results = []
    for scheme in SCHEMES:
        result = evaluate(scheme, known)
        result["for_you"] = bool(occupation and occupation in scheme.audiences)
        results.append(result)
    order = {"meets_checked": 0, "needs_info": 1, "not_eligible": 2}
    results.sort(key=lambda r: (not r["for_you"], order[r["status"]]))
    return results


def schemes_named_in(text: str) -> List[Scheme]:
    lowered = (text or "").lower()
    return [s for s in SCHEMES if any(k in lowered for k in s.keywords)]
