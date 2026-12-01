"""Typed contracts shared by the tools, the agents and the orchestrator.

Everything that moves between agents is one of these models, never free text:
an agent receives structured evidence and returns a structured result, so the
next agent (and the verifier) can check it field by field.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

Intent = Literal[
    "conversation",      # greeting, thanks, "what can you do"
    "memory",            # the user states facts about themselves
    "scheme_discovery",  # "which schemes suit me?"
    "question",          # a question answered from the documents (RAG)
    "eligibility",       # "am I eligible?"
    "guidance",          # documents needed, how to apply, deadlines
    "compare",           # what changed between versions
    "updates",           # Policy Watch alerts
    "impact",            # what a policy change means for this reader
    "discover",          # find official documents on government sites
]

ALL_INTENTS: tuple = (
    "conversation", "memory", "scheme_discovery", "question",
    "eligibility", "guidance", "compare", "updates", "impact", "discover",
)

ConditionStatus = Literal["SATISFIED", "NOT_SATISFIED", "UNKNOWN", "NEEDS_VERIFICATION"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- #
# Request
# --------------------------------------------------------------------------- #


class AgentAskRequest(_Model):
    question: str = Field(..., min_length=1, max_length=2000)
    history: List[str] = Field(default_factory=list, max_length=12)
    #: The chat is scoped to one document (opened from a document page).
    document_id: Optional[str] = Field(None, max_length=40)
    #: The document the conversation was last about, so "this scheme" resolves.
    context_document_id: Optional[str] = Field(None, max_length=40)
    personalize: bool = True
    external: bool = True
    top_k: int = Field(6, ge=1, le=12)


# --------------------------------------------------------------------------- #
# Intent
# --------------------------------------------------------------------------- #


class IntentResult(_Model):
    intents: List[Intent]
    method: Literal["rules", "llm", "rules+llm"] = "rules"
    confidence: Literal["high", "low"] = "high"
    #: The part of the message that belongs to each intent.
    sub_questions: Dict[str, str] = Field(default_factory=dict)
    #: "this scheme", "it", "the latest version" -- needs a document from context.
    refers_to_context: bool = False
    #: Year-like tokens the user named ("2018 vs 2019").
    years: List[str] = Field(default_factory=list)
    #: Fact keys stated in this message (values are never logged).
    stated_fact_keys: List[str] = Field(default_factory=list)
    normalized_text: str = ""
    #: "Does the new rule apply to farmers in Rajasthan?" -- a hypothetical reader.
    as_group: Optional[str] = None
    as_state: Optional[str] = None


# --------------------------------------------------------------------------- #
# Evidence and tool outputs
# --------------------------------------------------------------------------- #


class EvidencePassage(_Model):
    clause_id: str
    document_id: str
    version_id: str
    document_title: Optional[str] = None
    clause_number: Optional[str] = None
    heading: Optional[str] = None
    page_start: int
    page_end: int
    text: str
    score: float = 0.0
    rank: int = 0
    source_url: Optional[str] = None
    source_kind: str = "stored"


class DocumentRef(_Model):
    document_id: str
    title: str
    version_count: int = 1
    latest_version_id: Optional[str] = None
    latest_label: Optional[str] = None
    publication_date: Optional[str] = None
    score: float = 0.0


class Condition(_Model):
    id: str
    label: str
    status: ConditionStatus
    fact_key: Optional[str] = None
    your_value: Optional[str] = None
    value_from: Optional[str] = None
    ask: Optional[str] = None
    quote: Optional[str] = None
    clause_id: Optional[str] = None
    document_id: Optional[str] = None
    page: Optional[int] = None
    caveat: str = ""


class EligibilityResult(_Model):
    scheme: str
    title: str
    document_id: Optional[str] = None
    source: Literal["curated_rules", "document_conditions"]
    overall: Literal["not_eligible", "needs_info", "meets_checked", "no_conditions_found"]
    summary: str
    conditions: List[Condition] = Field(default_factory=list)
    questions: List[Dict[str, Any]] = Field(default_factory=list)
    as_of: Optional[str] = None
    url: Optional[str] = None


class GuidanceItem(_Model):
    kind: Literal["document", "step", "deadline"]
    text: str
    clause_id: str
    document_id: str
    version_id: str
    page: int


class GuidanceResult(_Model):
    document_id: Optional[str] = None
    items: List[GuidanceItem] = Field(default_factory=list)
    evidence: List[EvidencePassage] = Field(default_factory=list)


class ComparisonResult(_Model):
    status: Literal["compared", "single_version", "not_found", "failed"]
    document_id: Optional[str] = None
    title: Optional[str] = None
    base_version: Optional[Dict[str, Any]] = None
    compare_version: Optional[Dict[str, Any]] = None
    headline: str = ""
    counts: Dict[str, Any] = Field(default_factory=dict)
    rows: List[Dict[str, Any]] = Field(default_factory=list)
    rejected: int = 0
    message: str = ""


class UpdatesResult(_Model):
    follows: List[Dict[str, Any]] = Field(default_factory=list)
    alerts: List[Dict[str, Any]] = Field(default_factory=list)
    unread: int = 0


class ProfileResult(_Model):
    signed_in: bool
    #: Field names only; values stay in the tool output and never reach a log.
    profile: Dict[str, str] = Field(default_factory=dict)
    confirmed_facts: Dict[str, str] = Field(default_factory=dict)


class CitationCheck(_Model):
    marker: Optional[str] = None
    clause_id: str
    ok: bool
    reason: str = ""


class VerificationResult(_Model):
    status: Literal["verified", "partially_verified", "unverified", "nothing_to_verify"]
    checked: int = 0
    valid: int = 0
    citation_checks: List[CitationCheck] = Field(default_factory=list)
    unsupported_figures: List[str] = Field(default_factory=list)
    unknown_markers: List[str] = Field(default_factory=list)
    problems: List[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# Workflow
# --------------------------------------------------------------------------- #


class PlanStep(_Model):
    id: str
    agent: str
    tool: Optional[str] = None
    purpose: str
    depends_on: List[str] = Field(default_factory=list)


class TraceEvent(_Model):
    step: str
    agent: str
    status: Literal["running", "done", "skipped", "failed"]
    label: str
    detail: str = ""
    ms: Optional[float] = None
    tool: Optional[str] = None
