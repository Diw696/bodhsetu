"""Read personal facts out of what a user types. Rules only, no model call.

Precision matters far more than recall here. A wrong fact silently produces a
wrong eligibility verdict, so a statement is only read when it is plainly about
the speaker, and nothing is used until the user confirms it. Questions and
hypotheticals ("if my income were 3 lakh...") are ignored.

Caste, religion, disability and health are deliberately not collected: they are
sensitive, and no rule implemented here needs them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

__all__ = ["FactSpec", "FACTS", "ExtractedFact", "extract_facts", "normalise_value", "describe_fact"]

_YES_NO = ("yes", "no")
_QUALIFICATIONS = ("school", "iti", "diploma", "graduate", "postgraduate")


@dataclass(frozen=True)
class FactSpec:
    key: str
    label: str
    kind: str  # "money" | "number" | "choice"
    question: str
    choices: Tuple[str, ...] = ()
    minimum: float = 0
    maximum: float = 10**10
    unit: str = ""


def _yes_no(key: str, label: str, question: str) -> FactSpec:
    return FactSpec(key, label, "choice", question, _YES_NO)


FACTS: Dict[str, FactSpec] = {
    spec.key: spec
    for spec in (
        FactSpec("family_income", "Family income (per year)", "money",
                 "What is your family's total income in a year?"),
        FactSpec("age", "Age", "number", "How old are you?", minimum=5, maximum=110, unit="years"),
        FactSpec("class12_percentile", "Class 12 percentile", "number",
                 "What was your Class 12 percentile in your board?", maximum=100, unit="percentile"),
        FactSpec("exam_marks", "Last annual exam marks", "number",
                 "What percentage did you get in your last annual exam?", maximum=100, unit="%"),
        FactSpec("attendance", "Attendance", "number",
                 "What is your attendance percentage?", maximum=100, unit="%"),
        FactSpec("study_mode", "Mode of study", "choice",
                 "Is your course regular, distance, or a diploma?",
                 ("regular", "distance", "diploma", "not studying")),
        _yes_no("full_time_study", "In full-time education", "Are you in full-time education right now?"),
        _yes_no("full_time_job", "Employed full-time", "Do you have a full-time job?"),
        FactSpec("qualification", "Highest qualification", "choice",
                 "What is your highest completed qualification?", _QUALIFICATIONS),
        _yes_no("premier_institute", "Graduate of IIT/IIM/NLU/IISER/NID/IIIT",
                "Did you graduate from an IIT, IIM, NLU, IISER, NID or IIIT?"),
        _yes_no("other_scholarship", "Receiving another scholarship or fee waiver",
                "Do you already get another scholarship or fee waiver?"),
        _yes_no("family_govt_job", "A family member is a government employee",
                "Is anyone in your family a permanent government employee (serving or retired)?"),
        _yes_no("owns_farmland", "Family owns cultivable land",
                "Does your family own cultivable land recorded in the land records?"),
        _yes_no("pays_income_tax", "Paid income tax last year",
                "Did anyone in your family pay income tax in the last assessment year?"),
        FactSpec("monthly_pension", "Monthly pension", "money",
                 "Does anyone in your family get a pension? How much per month? (0 if none)"),
        _yes_no("registered_professional", "Practising registered professional",
                "Is anyone in your family a practising doctor, engineer, lawyer, CA or architect?"),
        # Asked only when a policy change depends on them (backend/app/impact/).
        _yes_no("nri_family", "A family member is a Non-Resident Indian (NRI)",
                "Is anyone in your family a Non-Resident Indian (NRI) for income-tax purposes?"),
        _yes_no("msme_registered", "Enterprise registered as an MSME (Udyam)",
                "Is your business registered as an MSME (Udyam registration)?"),
    )
}


@dataclass(frozen=True)
class ExtractedFact:
    key: str
    value: str
    said: str

    def to_dict(self) -> Dict[str, str]:
        return {"key": self.key, "value": self.value, "said": self.said,
                "label": FACTS[self.key].label, "display": describe_fact(self.key, self.value)}


def _rupees(number: str, unit: Optional[str]) -> int:
    value = float(number.replace(",", ""))
    scale = {"lakh": 100_000, "lac": 100_000, "lakhs": 100_000, "lacs": 100_000,
             "crore": 10_000_000, "crores": 10_000_000,
             "k": 1_000, "thousand": 1_000, "hazar": 1_000, "hazaar": 1_000}
    return int(round(value * scale.get((unit or "").lower(), 1)))


_AMOUNT = r"(?:rs\.?\s*|₹\s*|inr\s*)?(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?P<u>lakhs?|lacs?|crores?|thousand|hazar|hazaar|k\b)?"
# The speaker's own household: a possessive, or the clause opening with it.
# One parent's pay ("my father earns") is deliberately not family income.
_FAMILY = r"(?:(?:my|our)\s+(?:family|parents?|household)(?:'s)?|meri\s+family(?:\s+ki)?|mere\s+parents(?:\s+ki)?|hamari\s+family(?:\s+ki)?|^(?:family|parents))"
_RELATIVE = r"(?:my\s+(?:father|mother|parent|husband|wife|brother|sister)|someone in my family|a family member)"

Reader = Callable[["re.Match[str]"], Optional[str]]


def _const(value: str) -> Reader:
    return lambda _match: value


def _money(match: "re.Match[str]") -> Optional[str]:
    groups = match.groupdict()
    # "my family earns 25,000 a month" is not an annual figure.
    amount = _rupees(groups["n"], groups.get("u"))
    if groups.get("per") and re.search(r"month|mahine|mahina", groups["per"], re.I):
        amount *= 12
    # A bare small number ("income is 3") has no usable unit.
    return str(amount) if amount >= 1000 or amount == 0 else None


def _number(match: "re.Match[str]") -> Optional[str]:
    return match.group("n")


_PER = r"(?P<per>\s*(?:a|per|every|each|/)\s*(?:year|annum|month|saal|mahine|mahina)|\s*(?:yearly|annually|monthly))?"

# (fact key, pattern, reader). The first match per key in a clause wins.
_PATTERNS: Tuple[Tuple[str, str, Reader], ...] = (
    ("family_income",
     rf"\b{_FAMILY}\s+(?:annual\s+|yearly\s+|total\s+|monthly\s+)?(?:income\s+(?:is|of|=|:)|income|earns?|earning is|makes?|kamate hain|kamai)\s*(?:about|around|only|nearly|approximately)?\s*{_AMOUNT}{_PER}",
     _money),
    ("monthly_pension",
     rf"\b(?:{_RELATIVE}|i)\s+(?:gets?|receives?|has|have)\s+(?:a\s+)?(?:monthly\s+)?pension\s+of\s+{_AMOUNT}", _money),
    ("age", r"\b(?:i am|i'm|im)\s+(?:an?\s+)?(?P<n>\d{1,2})[- ]?(?:years?|yrs?|saal)[- ]?old\b", _number),
    ("age", r"\b(?:i am|i'm|im|my age is|meri (?:umar|umr|age))\s+(?P<n>\d{1,2})(?:\s*(?:years?(?:\s*old)?|yrs?|saal))?(?!\s*(?:%|percent|th\b|st\b|nd\b|rd\b|lakh|marks))\b", _number),
    ("class12_percentile", r"\b(?:i am|i'm|i was|i got|i scored|my (?:class 12 |12th )?percentile (?:is|was))\s+(?:in the\s+)?(?P<n>\d{1,2}(?:\.\d+)?)(?:th|st|nd|rd)?\s*percentile", _number),
    ("class12_percentile", r"\bmy (?:class 12|12th|class xii) percentile (?:is|was)\s+(?P<n>\d{1,2}(?:\.\d+)?)", _number),
    ("attendance", r"\b(?:my attendance is|meri attendance)\s+(?P<n>\d{1,3}(?:\.\d+)?)\s*(?:%|percent)?", _number),
    ("attendance", r"\bi have\s+(?P<n>\d{1,3}(?:\.\d+)?)\s*(?:%|percent)\s*attendance\b", _number),
    ("exam_marks", r"\bi (?:got|scored|have)\s+(?P<n>\d{1,3}(?:\.\d+)?)\s*(?:%|percent)\s*(?:marks\s*)?(?:in\s+(?:my\s+)?(?:last\s+|annual\s+|final\s+|previous\s+)+(?:exam|year|examination))", _number),
    ("study_mode", r"\b(?:i am|i'm|im)\b[^.]*\b(?:distance|correspondence|open university|ignou)\b", _const("distance")),
    ("study_mode", r"\b(?:i am|i'm|im|i study|i'm studying)\b[^.]*\b(?:regular (?:course|degree|college|b\.?tech|b\.?a|b\.?sc|b\.?com))", _const("regular")),
    ("study_mode", r"\b(?:i am|i'm|im)\b[^.]*\b(?:doing|pursuing|studying)\s+(?:a\s+)?diploma", _const("diploma")),
    ("full_time_study", r"\bi (?:am|'m) not (?:in full[- ]time (?:education|study|studies)|studying)", _const("no")),
    ("full_time_study", r"\b(?:i am|i'm|im)\b[^.]*\b(?:full[- ]time (?:student|course|education)|regular (?:student|course|college))", _const("yes")),
    ("full_time_job", r"\bi (?:do not|don't|dont) have a (?:full[- ]time )?job\b|\b(?:i am|i'm|im) (?:unemployed|not employed|jobless)\b", _const("no")),
    ("full_time_job", r"\b(?:i have a full[- ]time job|i (?:work|am working|'m working) full[- ]time)\b", _const("yes")),
    ("qualification", r"\b(?:i have (?:done|completed)|i completed|i finished|i am|i'm|i hold)\s+(?:a |an |my )?(?:mba|m\.?tech|m\.?a\b|m\.?sc|m\.?com|master'?s|post[- ]?graduat\w*|phd)", _const("postgraduate")),
    ("qualification", r"\b(?:i am a graduate|i have (?:done|completed) (?:my )?(?:graduation|b\.?tech|b\.?a\b|b\.?sc|b\.?com|bca|bba|degree)|i completed (?:my )?graduation)", _const("graduate")),
    ("qualification", r"\bi (?:have )?(?:passed|completed|finished) (?:my )?(?:12th|class 12|class xii|higher secondary|10th|class 10)", _const("school")),
    ("other_scholarship", r"\bi (?:do not|don't|dont) (?:get|receive|have) (?:any )?(?:other )?scholarship|\bi (?:am not|'m not) (?:getting|receiving) any (?:other )?scholarship", _const("no")),
    ("other_scholarship", r"\bi (?:already )?(?:get|receive|have) (?:a |another )(?:state )?(?:scholarship|fee waiver)", _const("yes")),
    ("family_govt_job", r"\b(?:no one|nobody) in my family (?:is |works )?(?:a |in a |for the )?(?:govt|government)|\bmy (?:father|mother|parents?) (?:is|are) not (?:a )?(?:govt|government)", _const("no")),
    ("family_govt_job", rf"\b{_RELATIVE}\s+(?:is|was)\s+(?:a\s+)?(?:permanent\s+|retired\s+|regular\s+)?(?:govt|government)\s+(?:employee|servant|officer|job)", _const("yes")),
    ("owns_farmland", r"\b(?:i|we|my family) (?:do not|don't|dont|does not|doesn't) (?:own|have) (?:any )?(?:farm ?land|agricultural land|cultivable land|land)", _const("no")),
    ("owns_farmland", r"\b(?:i|we|my family) (?:own|owns|have|has) (?:\d+(?:\.\d+)?\s*(?:acres?|hectares?|bigha)\s*(?:of\s*)?)?(?:farm ?land|agricultural land|cultivable land|(?<=acre of )land|(?<=acres of )land)", _const("yes")),
    ("pays_income_tax", r"\b(?:i|we|my (?:family|father|mother|parents?)) (?:do not|don't|dont|does not|doesn't|did not|didn't) pay (?:any )?income tax", _const("no")),
    # "nobody in my family pays income tax" must not be read as "my family pays".
    ("pays_income_tax", r"\b(?:no ?one|nobody|none of us|no member) (?:in|of) (?:my|our) (?:family|household) (?:pays?|paid|has paid|files?) (?:any )?income tax", _const("no")),
    ("pays_income_tax", r"(?<!in )(?<!of )\b(?:i|we|my (?:family|father|mother|parents?)) (?:pays?|paid) income tax", _const("yes")),
    ("registered_professional", r"\b(?:i am|i'm|my (?:father|mother|husband|wife) is) (?:a )?(?:practi[sc]ing )(?:doctor|engineer|lawyer|chartered accountant|ca\b|architect)", _const("yes")),
    ("premier_institute", r"\bi (?:graduated|passed out|did my (?:degree|b\.?tech|graduation)) from (?:an? )?(?:iit|iim|nlu|iiser|nid|iiit)\b", _const("yes")),
)

_COMPILED = tuple((k, re.compile(p, re.IGNORECASE), r) for k, p, r in _PATTERNS)

_QUESTION_OPENER = re.compile(
    r"^\s*(?:can|could|do|does|did|is|are|am|will|would|should|shall|what|how|who|when|where|which|why|may|kya)\b",
    re.IGNORECASE,
)
_HYPOTHETICAL = re.compile(r"\b(?:if|suppose|what if|agar|unless|assume|assuming|whether)\b", re.IGNORECASE)
_CLAUSE_BREAK = re.compile(
    r"(?<!\d)[.!?;](?!\d)|\n|,\s*(?=(?:so\s+|then\s+)?(?:can|could|do|am|is|will|what|how|which)\b)|\s+(?=(?:and\s+)?(?:can|could) i\b)",
    re.IGNORECASE,
)


def extract_facts(message: str) -> List[ExtractedFact]:
    """Facts the message *states* about its author, at most one per key."""
    found: Dict[str, ExtractedFact] = {}
    for clause in _CLAUSE_BREAK.split(message or ""):
        clause = clause.strip()
        if not clause or _QUESTION_OPENER.search(clause) or _HYPOTHETICAL.search(clause):
            continue
        for key, pattern, reader in _COMPILED:
            if key in found:
                continue
            match = pattern.search(clause)
            if not match:
                continue
            value = reader(match)
            cleaned = None if value is None else normalise_value(key, value)
            if cleaned is not None:
                found[key] = ExtractedFact(key, cleaned, clause[:200])
    return list(found.values())


def normalise_value(key: str, value: object) -> Optional[str]:
    """The stored form of a value, or ``None`` if it is not valid for the fact."""
    spec = FACTS.get(key)
    if spec is None:
        return None
    text = str(value).strip()
    if spec.kind == "choice":
        lowered = text.lower()
        return lowered if lowered in spec.choices else None
    if spec.kind == "money":
        match = re.fullmatch(_AMOUNT, text, re.IGNORECASE)
        if not match:
            return None
        amount = _rupees(match.group("n"), match.group("u"))
        return str(amount) if 0 <= amount <= spec.maximum else None
    try:
        number = float(text.rstrip("%").strip())
    except ValueError:
        return None
    if not spec.minimum <= number <= spec.maximum:
        return None
    return str(int(number)) if number == int(number) else str(number)


def _indian(amount: int) -> str:
    text = str(amount)
    if len(text) <= 3:
        return text
    head, tail = text[:-3], text[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail])


def describe_fact(key: str, value: str) -> str:
    spec = FACTS.get(key)
    if spec is None:
        return value
    if spec.kind == "money":
        return f"₹{_indian(int(value))}"
    if spec.kind == "number":
        return f"{value}%" if spec.unit == "%" else f"{value} {spec.unit}".strip()
    return value.capitalize()
