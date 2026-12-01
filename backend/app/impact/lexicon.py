"""From policy wording to the groups of people it concerns.

Each entry maps the words a policy actually uses to an audience key. Three
kinds of audience are kept apart:

* **citizen groups** -- matched against a profile's occupation (farmer, student...);
* **intermediaries** -- States, banks, departments, institutions: a change
  addressed to them reaches a citizen only *through* them, and is modelled so;
* **household / special groups** -- NRIs, pensioners, government employees:
  usually the subject of a condition, not an occupation.

Longest phrases are tried first, so "small and marginal farmers" is not read
as plain "farmers". A term only counts as a whole word or phrase.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

__all__ = ["AUDIENCES", "INTERMEDIARIES", "find_groups", "occupation_groups", "GroupHit"]

#: audience key -> (plain label, occupation keys it covers, policy terms)
AUDIENCES: Dict[str, Tuple[str, Tuple[str, ...], Tuple[str, ...]]] = {
    "small_farmer": ("Small and marginal farmers", ("farmer",),
                     ("small and marginal farmers", "small and marginal farmer", "small farmers", "marginal farmers")),
    "farmer_household": ("Farmer families", ("farmer",),
                         ("landholding farmers' families", "land holding farmers' families", "land holding farmers’ families",
                          "landholding farmers’ families", "farmer families", "farmers' families", "farmers’ families",
                          "farmer family", "landholder farmer family", "landholder farmer's family")),
    "farmer": ("Farmers", ("farmer",),
               ("farmers", "farmer", "cultivators", "cultivator", "landholders", "landholder", "land holders",
                "land holder", "kisan", "agriculturists", "tenant farmers", "sharecroppers")),
    "agri_worker": ("Agricultural workers", ("daily_wage", "farmer"),
                    ("agricultural labourers", "agricultural labourer", "agricultural workers", "farm labourers")),
    "student": ("Students", ("student",),
                ("students", "student", "scholars", "scholar", "student beneficiaries", "pupils", "learners",
                 "fellows", "interns", "trainees")),
    "youth": ("Young people", ("student", "job_seeker"), ("youth", "young persons", "candidates")),
    "msme": ("MSME and business owners", ("self_employed",),
             ("micro, small and medium enterprises", "micro enterprises", "micro enterprise", "small enterprises",
              "msmes", "msme", "enterprises", "entrepreneurs", "entrepreneur", "traders", "proprietors",
              "self-employed", "business units", "borrowers", "exporters")),
    "taxpayer": ("Taxpayers", ("salaried", "self_employed"),
                 ("taxpayers", "taxpayer", "assessees", "income tax payers", "persons who paid income tax")),
    "salaried": ("Salaried employees", ("salaried",),
                 ("salaried employees", "salaried employee", "employees", "employee", "workers in the organised sector")),
    "worker": ("Workers", ("daily_wage",), ("daily wage workers", "labourers", "workers", "unorganised workers")),
    "pensioner": ("Pensioners", ("retired",), ("pensioners", "pensioner", "retired persons", "senior citizens")),
    "women": ("Women", (), ("women", "woman", "girls", "girl child")),
    "rural_household": ("Rural households", (), ("rural households", "rural families", "villagers")),
    "minority": ("Minority communities", (), ("minority communities", "minorities")),
    "nri": ("Non-Resident Indians", (), ("non-resident indians", "non resident indians", "nris", "nri")),
    "govt_employee": ("Government employees", ("salaried",),
                      ("government employees", "officers and employees", "serving or retired officers")),
    "professional": ("Registered professionals", (),
                     ("doctors", "engineers", "lawyers", "chartered accountants", "architects")),
    "beneficiary": ("Beneficiaries of the scheme", (), ("beneficiaries", "beneficiary", "applicants", "applicant")),
}

#: Bodies that run a scheme. A change addressed to them is indirect for a citizen.
INTERMEDIARIES: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "state_government": ("State governments and UTs",
                         ("states / uts", "states/uts", "state governments", "state government", "states and uts",
                          "state/ut", "the states", "union territories", "ut administrations")),
    "bank": ("Banks and lenders", ("scheduled commercial banks", "commercial banks", "banks", "bank",
                                    "lending institutions", "regional rural banks", "cooperative banks", "lead banks",
                                    "financial institutions")),
    "insurer": ("Insurance companies", ("insurance companies", "insurance company", "insurers")),
    "department": ("Government departments and officials",
                   ("ministry", "department", "officials", "officers", "district collector", "nodal officer",
                    "project monitoring unit", "pmu", "committee", "secretary", "dac&fw")),
    "institution": ("Educational institutions", ("educational institutions", "institutions", "universities",
                                                  "colleges", "schools", "institutes")),
    "employer": ("Employers", ("employers", "employer")),
}

_TERMS: List[Tuple[str, str, bool]] = sorted(
    [(term, key, False) for key, (_, _, terms) in AUDIENCES.items() for term in terms]
    + [(term, key, True) for key, (_, terms) in INTERMEDIARIES.items() for term in terms],
    key=lambda t: -len(t[0]),
)

#: Words that make a group the *subject* of the provision, in the same sentence.
_SUBJECT_CUES = re.compile(
    r"\b(?:shall|must|will be|are|is|eligible|entitled|excluded|exempted|required|liable|benefit|"
    r"receive|paid|allowed|covered|ineligible|not be|may avail|can avail)\b", re.IGNORECASE)


class GroupHit(Tuple[str, str, bool, str]):
    """(audience key, the matched term, is_intermediary, sentence)."""


def _norm(text: str) -> str:
    return " ".join((text or "").replace("’", "'").split()).lower()


def find_groups(sentence: str) -> List[Tuple[str, str, bool]]:
    """Audiences named in one sentence: ``(key, term as written, intermediary?)``.

    A longer phrase consumes its words, so one mention is one group.
    """
    flat = _norm(sentence)
    taken = [False] * len(flat)
    found: List[Tuple[str, str, bool]] = []
    for term, key, inter in _TERMS:
        pattern = re.compile(r"(?<![a-z])" + re.escape(_norm(term)) + r"(?![a-z])")
        for m in pattern.finditer(flat):
            if any(taken[m.start():m.end()]):
                continue
            for i in range(m.start(), m.end()):
                taken[i] = True
            if all(k != key for k, _, _ in found):
                found.append((key, term, inter))
    return found


def is_subject(sentence: str) -> bool:
    return bool(_SUBJECT_CUES.search(sentence or ""))


def label_of(key: str) -> str:
    if key in AUDIENCES:
        return AUDIENCES[key][0]
    if key in INTERMEDIARIES:
        return INTERMEDIARIES[key][0]
    return key.replace("_", " ").title()


def occupation_groups(occupation_key: str) -> List[str]:
    """Audience keys a profile occupation belongs to."""
    return [key for key, (_, occs, _) in AUDIENCES.items() if occupation_key in occs]


def serves(intermediary: str) -> Optional[str]:
    """What an intermediary's change reaches, in words."""
    return {"state_government": "the people your State registers or pays",
            "bank": "the bank's customers and borrowers",
            "insurer": "insured people",
            "department": "applicants and beneficiaries",
            "institution": "students of those institutions",
            "employer": "employees"}.get(intermediary)
