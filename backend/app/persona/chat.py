"""What persona memory does inside a chat turn.

Two things, both without a model call:

* a message that states facts has them **proposed** for saving; nothing is used
  or kept as true until the user confirms;
* "am I eligible?" is answered by the rules, with each condition's quote, not by
  a language model reading passages.

A personal fact stated in the current message is used for that one answer, and
labelled as not yet saved.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

from backend.app.persona.facts import ExtractedFact, extract_facts
from backend.app.persona.rules import SCHEMES, Known, evaluate, known_values, schemes_named_in
from rag_module.followup import contextualize
from rag_module.personalization import occupation_key

logger = logging.getLogger("niyamsetu.persona")

__all__ = ["PersonaTurn", "persona_turn", "is_eligibility_question"]

_ELIGIBILITY = re.compile(
    r"\b(?:am i (?:still )?(?:eligible|qualified)|do i qualify|can i (?:apply|get|avail|receive|claim)"
    r"|will i (?:get|qualify|be eligible)|would i (?:be eligible|qualify)|check my eligibility"
    r"|(?:which|what) (?:schemes? )?am i eligible|am i entitled)\b",
    re.IGNORECASE,
)
_ALL_SCHEMES = re.compile(r"\b(?:which|what|any) (?:government )?schemes?\b|\bcheck my eligibility\b", re.IGNORECASE)
_ASKS = re.compile(
    r"\?|^\s*(?:can|could|do|does|is|are|am|will|would|should|what|how|who|when|where|which|why|tell|explain|show)\b",
    re.IGNORECASE,
)


def is_eligibility_question(text: str) -> bool:
    return bool(_ELIGIBILITY.search(text or ""))


@dataclass
class PersonaTurn:
    #: Facts offered for saving on this turn.
    proposed: List[Dict[str, str]] = field(default_factory=list)
    #: Set when this turn is answered here rather than by retrieval.
    kind: Optional[str] = None
    answer: str = ""
    eligibility: List[Dict[str, Any]] = field(default_factory=list)


def persona_turn(
    question: str,
    history: Sequence[str],
    profile: Mapping[str, str],
    contact: Optional[str],
    store: Any,
) -> PersonaTurn:
    """Never raises: if memory is unavailable the chat carries on without it."""
    turn = PersonaTurn()
    if not contact:
        return turn
    stated = extract_facts(question)
    try:
        confirmed = store.confirmed(contact)
        for fact in stated:
            if store.propose(contact, fact.key, fact.value, fact.said):
                turn.proposed.append(fact.to_dict())
    except Exception as exc:  # noqa: BLE001 - memory is optional
        logger.warning("profile memory unavailable (%s)", type(exc).__name__)
        return turn

    resolved = contextualize(question, history)
    if is_eligibility_question(question):
        named = schemes_named_in(resolved)
        if not named and _ALL_SCHEMES.search(question):
            occupation = occupation_key(profile) if profile else "general"
            named = [s for s in SCHEMES if occupation in s.audiences] or list(SCHEMES)
        if named:
            _answer_eligibility(turn, named, confirmed, stated, profile)
            return turn

    if turn.proposed and not _ASKS.search(question.strip()):
        turn.kind = "memory"
        turn.answer = (
            "Thanks. Should I remember this? I only use details you confirm, they stay in "
            "this app, and you can delete them on the My Profile page."
        )
    return turn


def _answer_eligibility(
    turn: PersonaTurn,
    schemes: Sequence[Any],
    confirmed: Mapping[str, str],
    stated: Sequence[ExtractedFact],
    profile: Mapping[str, str],
) -> None:
    known = known_values(confirmed, profile)
    for fact in stated:
        known[fact.key] = Known(fact.value, origin="this message (not saved yet)")
    turn.eligibility = [evaluate(scheme, known) for scheme in schemes]
    turn.kind = "eligibility"
    lines = [f"{result['short']}: {result['summary']}" for result in turn.eligibility]
    first_question = next(
        (q["question"] for r in turn.eligibility for q in r["questions"]), None
    )
    if first_question:
        lines.append(f"To go further, tell me: {first_question}")
    lines.append(
        "These results come from fixed rules, not from the AI model. Each condition below "
        "is quoted from the scheme document, so you can check it yourself."
    )
    turn.answer = "\n\n".join(lines)
