"""Typed contracts for policy impact: what a change does, and what it means for one person.

Four layers are kept apart on purpose, and every object says which it is:

* verified policy facts  -- ``ImpactEvidence`` (a verbatim quote, its clause and page);
* extracted interpretation -- ``ChangeImpact`` (groups, type, direction, conditions),
  each field naming the evidence it rests on and whether rules or a model produced it;
* profile facts            -- ``FactUse`` (where each value came from);
* the deterministic verdict -- ``ImpactAssessment``.

The model-written explanation lives outside these, in ``explainer.py``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

ChangeType = Literal["BENEFIT", "OBLIGATION", "RESTRICTION", "ELIGIBILITY", "EXCLUSION", "FINANCIAL",
                     "PROCEDURAL", "DEADLINE", "ADMINISTRATIVE", "INFORMATIONAL", "OTHER"]
Direction = Literal["INTRODUCED", "REMOVED", "EXPANDED", "NARROWED", "INCREASED", "DECREASED", "EXTENDED",
                    "SHORTENED", "TRANSFERRED", "CLARIFIED", "UNCHANGED", "UNCERTAIN"]
GroupRole = Literal["direct", "intermediary", "mentioned"]
DateKind = Literal["publication", "revision", "effective", "deadline", "temporary_extension", "other"]
Verdict = Literal["DIRECT_IMPACT", "POSSIBLE_IMPACT", "NO_DEMONSTRATED_IMPACT", "INSUFFICIENT_EVIDENCE"]
Origin = Literal["rules", "model"]

CHANGE_TYPES = ChangeType.__args__  # type: ignore[attr-defined]
DIRECTIONS = Direction.__args__  # type: ignore[attr-defined]
VERDICTS = Verdict.__args__  # type: ignore[attr-defined]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImpactEvidence(_Model):
    id: str                       # stable within a pair: "<row_id>:old" / "<row_id>:new:2"
    side: Literal["old", "new"]
    document_id: str
    version_id: str
    clause_id: Optional[str] = None
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    quote: str                    # verbatim sentence from the clause text
    supports: str = "change"      # change | group | condition | date
    verified: bool = False        # quote found in the clause AND the clause's page evidence resolved


class AffectedGroup(_Model):
    group: str                    # audience key, e.g. "farmer", "bank"
    label: str                    # plain name, e.g. "Farmers"
    term: str                     # the policy's own words that named it
    role: GroupRole
    via: Optional[str] = None     # for an intermediary: the group it serves
    evidence_id: Optional[str] = None
    origin: Origin = "rules"


class ImpactCondition(_Model):
    id: str
    fact: str                     # profile/fact key it depends on: "state", "age", "nri_family"...
    label: str                    # plain description: "Families with a Non-Resident Indian member"
    test: Dict[str, Any]          # {"op": "in"|"eq"|"lte"|"gte"|"between", "value": ...}
    applies_when: Literal["met", "not_met"] = "met"
    #: False when the limit is stated elsewhere in the passage, not in the changed sentence:
    #: it then makes a match uncertain rather than ruling one out.
    strict: bool = True
    #: For an exclusion, the provision applies (excludes) when the condition is met.
    evidence_id: Optional[str] = None


class ImpactDate(_Model):
    kind: DateKind
    value: str                    # as printed
    iso: Optional[str] = None
    evidence_id: Optional[str] = None


class ChangeImpact(_Model):
    row_id: str
    change_id: Optional[str] = None
    base_version_id: str
    compare_version_id: str
    document_id: str
    headline: str
    category: str
    tier: str
    change_type: ChangeType
    direction: Direction
    type_origin: Origin = "rules"
    affected_groups: List[AffectedGroup] = Field(default_factory=list)
    states: List[str] = Field(default_factory=list)
    #: The citizen groups the whole document is mainly about (how often it names them):
    #: what "beneficiaries" means here, and whom an intermediary's change reaches.
    scheme_groups: List[str] = Field(default_factory=list)
    conditions: List[ImpactCondition] = Field(default_factory=list)
    dates: List[ImpactDate] = Field(default_factory=list)
    evidence: List[ImpactEvidence] = Field(default_factory=list)
    uncertain_match: bool = False
    confidence: Literal["HIGH", "MEDIUM", "LOW"] = "HIGH"
    summary: str = ""             # one plain sentence, from rules
    extractor_version: str = ""


class FactUse(_Model):
    key: str
    label: str
    display: str                  # what is shown to the user (never sent to a model)
    source: Literal["signup", "confirmed"]


class ImpactAssessment(_Model):
    row_id: str
    base_version_id: str
    compare_version_id: str
    document_id: str
    verdict: Verdict
    reason: str                   # plain sentence for the user; may contain their own values
    model_reason: str             # the same, with confirmed-fact values replaced by their names
    matched_facts: List[str] = Field(default_factory=list)   # "occupation=farmer"
    missing_facts: List[Dict[str, Any]] = Field(default_factory=list)  # {key, label, question, kind, choices}
    evidence_ids: List[str] = Field(default_factory=list)
    path: Literal["direct", "indirect", "mentioned", "none"] = "none"
    inputs_hash: str = ""
    assessment_version: str = ""
    assessed_at: Optional[str] = None
    dismissed: bool = False
