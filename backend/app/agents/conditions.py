"""Eligibility conditions read out of an uploaded document, by rules.

The curated rules in ``persona/rules.py`` cover three schemes whose quotes were
checked by hand. A freshly uploaded PDF has no such rules, so this module reads
the retrieved eligibility passages and turns the conditions it can *parse* into
the same deterministic tests (``between``, ``at_most``, ``above``...). Each one
keeps the exact sentence it came from, the clause id and the page.

What it does not do, on purpose:

* No model reads a condition or decides a verdict. A sentence that looks like a
  condition but is not one of the parseable kinds (domicile, caste category,
  "must be enrolled in a recognised institution") becomes NEEDS_VERIFICATION
  with its quote, never a guess.
* A fact the user has not given stays UNKNOWN.

The parser is narrow, and a condition phrased in an unexpected way is missed
rather than misread. That trade is deliberate: a missed condition is shown as
"check the remaining conditions in the document"; a misread one would be a
false verdict.
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from backend.app.agents.schemas import Condition, EligibilityResult, EvidencePassage
from backend.app.persona.facts import FACTS
from backend.app.persona.rules import (
    MET,
    NOT_MET,
    Known,
    above,
    at_most,
    between,
)

__all__ = ["extract_conditions", "evaluate_conditions", "STATUS"]

STATUS = {MET: "SATISFIED", NOT_MET: "NOT_SATISFIED"}

#: Sentence ends, but not after "Rs." / "No." / "Sl." ("Rs. 2.5 lakh" is one sentence).
SENTENCE_BREAK = re.compile(r"(?<=[.;:])(?<![Rr]s\.)(?<!No\.)(?<!Sl\.)\s+(?=[A-Z(\d])|\n+")
_SENTENCE = SENTENCE_BREAK
_NUM = r"(\d{1,3}(?:,\d{2,3})*(?:\.\d+)?)"
_UNIT = r"\s*(lakhs?|lacs?|lakh|crores?|thousand)?"

_AGE_RANGE = re.compile(
    r"\bage[ds]?\b[^.]{0,40}?\b(?:between|from|of)?\s*(\d{2})\s*(?:to|-|–|and)\s*(\d{2})\s*years"
    r"|\b(\d{2})\s*(?:to|-|–)\s*(\d{2})\s*years?\s*(?:of age|old)?",
    re.IGNORECASE,
)
_AGE_MAX = re.compile(
    r"\b(?:upper age limit|maximum age|age[^.]{0,30}?not (?:be )?(?:more|exceed|above)[^.\d]{0,15}"
    r"|not (?:more|older) than|below the age of|under the age of)\D{0,15}(\d{2})\s*years",
    re.IGNORECASE,
)
_AGE_MIN = re.compile(
    r"\b(?:minimum age|lower age limit|at least|not less than|above the age of|completed)\D{0,15}(\d{2})\s*years(?: of age)?",
    re.IGNORECASE,
)
_INCOME = re.compile(
    r"\b(?:annual |gross |total )?(?:family |parental |household |parental/family )?income\b[^.]{0,90}?"
    r"(?:not (?:exceed|be more than|more than)|does not exceed|should not exceed|up ?to|upto|less than|below|within|"
    r"ceiling of|limit of|maximum of|exceeds?|more than|above)\s*(?:rs\.?|₹|inr)?\s*" + _NUM + _UNIT,
    re.IGNORECASE,
)
_PER_MONTH = re.compile(r"per month|a month|monthly|p\.m\.", re.IGNORECASE)
_MARKS = re.compile(
    # "marks"/"aggregate" is required: "at least 25% of priority sector lending" is not a marks rule.
    r"\b(?:minimum|at least|not less than|secured|scored|obtained)\s*(?:of\s*)?(\d{2}(?:\.\d+)?)\s*(?:%|per ?cent|percent)\s*(?:marks|aggregate)\b",
    re.IGNORECASE,
)
_PERCENTILE = re.compile(r"\babove\s*(\d{2})\s*(?:th)?\s*percentile", re.IGNORECASE)
_CONDITIONISH = re.compile(
    r"\b(?:eligib\w*|should be|must be|must have|shall be|should have|not be eligible|are not eligible|"
    r"resident|domicile|citizen|enrolled|recogni[sz]ed|excluded|exclusion|shall not|will not be)\b",
    re.IGNORECASE,
)


def _money(number: str, unit: Optional[str]) -> float:
    value = float(number.replace(",", ""))
    unit = (unit or "").lower()
    if unit.startswith(("lakh", "lac")):
        value *= 100_000
    elif unit.startswith("crore"):
        value *= 10_000_000
    elif unit == "thousand":
        value *= 1_000
    return value


def _sentences(passage: EvidencePassage) -> Iterable[str]:
    for sentence in _SENTENCE.split(passage.text or ""):
        sentence = sentence.strip()
        if 12 <= len(sentence) <= 600:
            yield sentence


def extract_conditions(passages: Sequence[EvidencePassage], limit_unparsed: int = 5) -> List[Tuple[Condition, object]]:
    """``(condition, test)`` pairs. ``test`` is ``None`` for NEEDS_VERIFICATION."""
    found: List[Tuple[Condition, object]] = []
    seen_keys: Dict[str, bool] = {}
    unparsed = 0

    def add(cid: str, label: str, fact: Optional[str], test, sentence: str, p: EvidencePassage) -> None:
        found.append((
            Condition(
                id=cid, label=label, status="UNKNOWN" if test else "NEEDS_VERIFICATION",
                fact_key=fact, quote=sentence, clause_id=p.clause_id,
                document_id=p.document_id, page=p.page_start,
            ),
            test,
        ))

    for p in passages:
        for sentence in _sentences(p):
            parsed = False
            m = _AGE_RANGE.search(sentence)
            if m and "age" not in seen_keys:
                low, high = [int(x) for x in (m.group(1, 2) if m.group(1) else m.group(3, 4))]
                if 5 <= low < high <= 100:
                    add("age_range", f"Aged {low} to {high}", "age", between(low, high), sentence, p)
                    seen_keys["age"] = parsed = True
            if not parsed and "age" not in seen_keys:
                m = _AGE_MAX.search(sentence)
                if m and 10 <= int(m.group(1)) <= 100:
                    add("age_max", f"Aged {m.group(1)} or under", "age", at_most(int(m.group(1))), sentence, p)
                    seen_keys["age"] = parsed = True
                else:
                    m = _AGE_MIN.search(sentence)
                    if m and "age" in sentence.lower() and 10 <= int(m.group(1)) <= 100:
                        add("age_min", f"Aged at least {m.group(1)}", "age",
                            above(int(m.group(1)) - 0.5), sentence, p)
                        seen_keys["age"] = parsed = True
            m = _INCOME.search(sentence)
            if m and "income" not in seen_keys and not _PER_MONTH.search(sentence):
                limit = _money(m.group(1), m.group(2))
                if limit >= 10_000:
                    add("income_max", f"Family income up to ₹{limit:,.0f} a year", "family_income",
                        at_most(limit), sentence, p)
                    seen_keys["income"] = parsed = True
            m = _PERCENTILE.search(sentence)
            if m and "percentile" not in seen_keys:
                add("percentile_min", f"Above the {m.group(1)}th percentile", "class12_percentile",
                    above(float(m.group(1))), sentence, p)
                seen_keys["percentile"] = parsed = True
            m = _MARKS.search(sentence)
            if m and "marks" not in seen_keys and not parsed:
                add("marks_min", f"At least {m.group(1)}% marks", "exam_marks",
                    above(float(m.group(1)) - 0.001), sentence, p)
                seen_keys["marks"] = parsed = True
            # A heading ("Eligibility.") is not a condition: it needs a real sentence.
            if (not parsed and unparsed < limit_unparsed and len(sentence.split()) >= 5
                    and _CONDITIONISH.search(sentence)):
                if not any(c.quote == sentence for c, _ in found):
                    add(f"verify_{unparsed + 1}", "Condition to check yourself", None, None, sentence, p)
                    unparsed += 1
    return found


def evaluate_conditions(
    pairs: Sequence[Tuple[Condition, object]],
    known: Mapping[str, Known],
    *,
    scheme: str,
    title: str,
    document_id: Optional[str],
    url: Optional[str] = None,
) -> EligibilityResult:
    conditions: List[Condition] = []
    questions: List[Dict[str, object]] = []
    for condition, test in pairs:
        if test is None:
            conditions.append(condition)
            continue
        fact = known.get(condition.fact_key or "")
        outcome = test(fact) if fact is not None else None
        update = {"status": STATUS.get(outcome, "UNKNOWN")}
        if fact is not None:
            update.update(your_value=fact.display(condition.fact_key), value_from=fact.origin)
        else:
            spec = FACTS.get(condition.fact_key or "")
            update["ask"] = spec.question if spec else None
            if spec and all(q["fact_key"] != spec.key for q in questions):
                questions.append({"fact_key": spec.key, "question": spec.question,
                                  "kind": spec.kind, "choices": list(spec.choices)})
        conditions.append(condition.model_copy(update=update))

    decidable = [c for c in conditions if c.status != "NEEDS_VERIFICATION"]
    failed = [c for c in conditions if c.status == "NOT_SATISFIED"]
    unknown = [c for c in conditions if c.status == "UNKNOWN"]
    to_check = len(conditions) - len(decidable)
    if not conditions:
        overall, summary = "no_conditions_found", (
            "I could not find eligibility conditions I can check in this document. "
            "Read its eligibility section yourself.")
    elif failed:
        overall, summary = "not_eligible", f"Not eligible: {failed[0].label.lower()} is not met."
    elif unknown:
        overall = "needs_info"
        summary = (f"{len(decidable) - len(unknown)} of {len(decidable)} checkable conditions met so far; "
                   f"{len(unknown)} need a detail from you.")
    elif decidable:
        overall = "meets_checked"
        summary = f"You meet the {len(decidable)} condition(s) I could check."
    else:
        overall, summary = "needs_info", "None of the conditions found can be checked automatically."
    if to_check:
        summary += f" {to_check} more condition(s) must be checked by you; they are quoted below."
    return EligibilityResult(
        scheme=scheme, title=title, document_id=document_id, source="document_conditions",
        overall=overall, summary=summary, conditions=conditions,
        questions=questions if not failed else [], url=url,
    )
