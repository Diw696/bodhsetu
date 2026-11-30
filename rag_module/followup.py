"""Chat memory: make a follow-up question searchable on its own.

"What about its age limit?" retrieves nothing useful by itself, because the
thing being asked about is in the previous message. This module decides
whether a question leans on the conversation and, if it does, carries the
earlier question's words into the search.

It is deliberately rule-based. A model call could rewrite more fluently, but it
would cost a second request on every turn against a metered key, add latency,
and could invent a topic the user never mentioned. Concatenating the user's own
earlier words cannot.

Only the user's previous *questions* are used, never earlier answers, so a
wrong answer cannot become the premise of the next search.
"""

from __future__ import annotations

import re
from typing import List, Sequence

__all__ = ["is_follow_up", "previous_context", "contextualize", "MAX_HISTORY"]

#: How many earlier questions are ever consulted.
MAX_HISTORY = 4

_OPENERS = re.compile(
    r"^\s*(and|also|but|so|then|what about|how about|and what|and how|and who|"
    r"and where|and when|ok(?:ay)? (?:and|so|then)|aur)\b",
    re.IGNORECASE,
)

#: Words that point at something already mentioned.
_REFERENCES = re.compile(
    r"\b(it|its|it's|they|them|their|theirs|that (?:scheme|policy|one|document|"
    r"scholarship|internship|card|committee|limit)|this (?:scheme|policy|one|"
    r"scholarship|internship|card|committee)|the same|these|those|one)\b",
    re.IGNORECASE,
)

#: A question that names its own subject is not a follow-up even if it says
#: "it": these are the shapes of a named scheme or body.
_NAMED_SUBJECT = re.compile(
    r"\b(PM[- ]?[A-Z][A-Za-z]+|[A-Z]{3,}|Kisan|Ombudsperson Regulations)\b"
)

_FILLER = {
    "a", "an", "and", "are", "about", "also", "be", "but", "can", "could", "do",
    "does", "for", "from", "get", "give", "how", "i", "if", "in", "is", "it",
    "its", "many", "me", "much", "my", "need", "of", "ok", "okay", "on", "or",
    "so", "tell", "that", "the", "their", "them", "then", "there", "they",
    "this", "those", "these", "to", "what", "when", "where", "which", "who",
    "why", "will", "with", "would", "you", "get", "pay", "apply", "same", "one",
}


def _content(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _FILLER]


def is_follow_up(question: str) -> bool:
    """Whether the question depends on what was asked before."""
    if _NAMED_SUBJECT.search(question or ""):
        return False
    if _OPENERS.search(question or ""):
        return True
    if _REFERENCES.search(question or ""):
        return True
    # "How do I renew?" / "Eligibility?" -- too little to search on.
    return len(_content(question)) <= 1


def previous_context(history: Sequence[str]) -> List[str]:
    """The earlier question(s) that give a follow-up its subject.

    Walks back until it reaches a question that stands on its own, so a chain
    ("tell me about X" -> "what about its age limit?" -> "and the stipend?")
    keeps X.
    """
    chain: List[str] = []
    for earlier in reversed([h.strip() for h in history if h and h.strip()][-MAX_HISTORY:]):
        chain.append(earlier)
        if not is_follow_up(earlier):
            break
    chain.reverse()
    # The subject (first) and the most recent turn are what matter.
    return chain if len(chain) <= 2 else [chain[0], chain[-1]]


def contextualize(question: str, history: Sequence[str]) -> str:
    """The text to search with: the question, preceded by its subject if needed."""
    if not history or not is_follow_up(question):
        return question
    context = previous_context(history)
    return " ".join([*context, question]) if context else question
