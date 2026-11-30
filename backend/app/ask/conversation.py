"""The conversational turns that are not document questions.

Ask used to send *everything* to retrieval. "hi" was searched for in the
policy corpus and answered with whatever clause happened to rank first, which
is how a farmer typing a greeting met an engineering internship policy.

This module answers three kinds of turn itself, before retrieval runs:

* **greeting / small talk / "what can you do"** -- a reply that uses the
  person's profile ("you're a farmer from Rajasthan..."), never the corpus.
* **"what suits me?"** -- scheme cards picked from the curated official
  registry for this person's occupation, each with a link to the official
  PDF and an "add to my documents" action. The card text is the registry's
  human-written one-line summary; no model writes it, so nothing on a card is
  generated.
* everything else -- returns ``None`` and the normal grounded Ask runs.

The profile and first name are read server-side; this module sends nothing
anywhere and calls no model, so these replies are instant and free.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

from rag_module.external.registry import OFFICIAL_SOURCES
from rag_module.personalization import (
    clean_profile,
    occupation_key,
    is_personal_question,
    is_pure_intent_question,
)

__all__ = ["ConversationReply", "classify", "reply_for", "schemes_for"]

_GREETING = re.compile(
    r"^\s*(hi+|hello+|hey+|hii+|helo|namaste|namaskar|hola|good\s+(morning|afternoon|evening)|"
    r"sat\s+sri\s+akal|ram\s+ram|yo)\b[\s!.,?]*([a-z]+[\s!.,?]*)?$",
    re.IGNORECASE,
)
_THANKS = re.compile(
    r"^\s*(thanks?|thank\s+you|thx|ty|ok(ay)?|cool|great|nice|bye|goodbye|dhanyavad|shukriya)\b[\s!.,]*$",
    re.IGNORECASE,
)
_ABOUT = re.compile(
    r"^\s*(who\s+are\s+you|what\s+(can|do)\s+you\s+do|what\s+is\s+(this|bodhsetu)|help|how\s+does\s+this\s+work)\b",
    re.IGNORECASE,
)
_RECOMMEND = re.compile(
    r"\b(suit|suits|suitable|recommend|suggest|eligible\s+for|what\s+can\s+i\s+(do|get|apply)|"
    r"which\s+(govt|government)?\s*(polic|scheme|yojana)|best\s+(polic|scheme)|"
    r"(polic|scheme|yojana)\w*\s+for\s+me|help\s+me|opportunit)",
    re.IGNORECASE,
)


@dataclass
class ConversationReply:
    kind: str  # greeting | smalltalk | about | recommendations
    answer: str
    schemes: List[Dict[str, Any]] = field(default_factory=list)
    suggested_questions: List[str] = field(default_factory=list)


def classify(question: str, profile: Mapping[str, str]) -> Optional[str]:
    """``greeting``, ``smalltalk``, ``about``, ``recommendations`` or None."""
    q = (question or "").strip()
    if not q:
        return None
    if _GREETING.match(q):
        return "greeting"
    if _THANKS.match(q):
        return "smalltalk"
    if _ABOUT.match(q):
        return "about"
    # "Which policies suit me?" names no topic of its own: that is a request
    # for suggestions, not a lookup. A question that names something
    # ("does PM-KISAN suit me?") goes to the grounded Ask instead.
    if _RECOMMEND.search(q) and is_personal_question(q) and is_pure_intent_question(q):
        return "recommendations"
    return None


def schemes_for(profile: Mapping[str, str]) -> List[Dict[str, Any]]:
    """Registry entries meant for this person's occupation, as cards."""
    # Every occupation in the profile dropdown maps to a key, and every
    # registry entry lists the keys it is meant for. "Other", "Prefer not to
    # say" and no profile all map to "general" (Jan Dhan, Atal Pension...).
    key = occupation_key(profile)
    cards = []
    for source in OFFICIAL_SOURCES:
        if key in (source.get("audiences") or []):
            cards.append(
                {
                    "id": source["id"],
                    "title": source["title"],
                    "publisher": source["publisher"],
                    "summary": source.get("summary"),
                    "as_of": source["as_of"],
                    "url": source["url"],
                    "short": source.get("short"),
                }
            )
    # Most specific first: a scheme meant only for this occupation outranks
    # one meant for everybody.
    by_id = {str(src["id"]): len(src.get("audiences") or []) for src in OFFICIAL_SOURCES}
    cards.sort(key=lambda c: by_id.get(str(c["id"]), 99))
    return cards


def _who(profile: Mapping[str, str]) -> str:
    """'a farmer from Rajasthan, aged 18–25' -- only the parts we know."""
    p = clean_profile(profile)
    occupation = p.get("primary_occupation")
    bits = []
    if occupation:
        bits.append(f"{_article(occupation)} {occupation.split('(')[0].strip().lower()}")
    place = ", ".join(x for x in (p.get("district"), p.get("state")) if x)
    if place:
        bits.append(f"from {place}")
    if p.get("age_group"):
        age = p['age_group']
        bits.append(f"aged {age[0].lower() + age[1:] if age.split()[0] in ('Under', 'Above') else age}")
    return " ".join(bits[:2]) + (f", {bits[2]}" if len(bits) > 2 else "")


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def reply_for(
    kind: str, profile: Mapping[str, str], first_name: Optional[str] = None
) -> ConversationReply:
    p = clean_profile(profile)
    name = f" {first_name}" if first_name else ""
    who = _who(p)
    # BodhSetu's purpose is policy change and its impact on people; scheme
    # suggestions remain available when asked for, but are not offered here.
    starters = [
        "What changed in the latest version?",
        "How does this policy affect me?",
        "What new obligations or deadlines are there?",
    ]

    if kind == "greeting":
        if who:
            text = (
                f"Hi{name}! You're {who}. Ask me about any policy in your collection: "
                "I'll show what changed between its versions, which changes concern people "
                "like you, and the exact clause and page behind every answer."
            )
        else:
            text = (
                f"Hi{name}! Ask me about any policy in your collection: I'll show what changed "
                "between its versions and quote the clause and page behind every answer. "
                "Complete your profile (occupation, state, age) so I can point out the changes "
                "that concern you."
            )
        return ConversationReply(kind, text, suggested_questions=starters)

    if kind == "smalltalk":
        return ConversationReply(
            kind,
            f"You're welcome{name}! Ask me whenever a policy changes and you want to know what it means for you.",
            suggested_questions=starters,
        )

    if kind == "about":
        return ConversationReply(
            kind,
            "I'm BodhSetu. I read official policy documents and their new versions, (1) explain "
            "what a policy says, (2) show exactly what changed between two versions, checked "
            "against both, and (3) point out the changes that concern people like you, from "
            "your confirmed profile. Every statement quotes its clause and page; if a document "
            "doesn't say something, I tell you.",
            suggested_questions=starters,
        )

    # recommendations
    cards = schemes_for(p)
    if cards and occupation_key(p) == "general":
        text = (
            "Here are schemes open to most people. Add your occupation to your profile "
            "and I can suggest ones meant specifically for you. Open the official document "
            "to read or download it, or add it to your documents and ask me about it."
        )
        names = list(dict.fromkeys(c["short"] for c in cards if c.get("short")))
        return ConversationReply(kind, text, schemes=cards,
                                 suggested_questions=[f"Who can apply for {n}?" for n in names[:3]])
    if cards:
        text = (
            f"Here are government schemes meant for people like you{(' (' + who + ')') if who else ''}. "
            "Open the official document to read or download it, or add it to your documents "
            "so I can answer detailed questions from it, for example who is eligible and how to apply."
        )
        names: List[str] = []
        for c in cards:
            if c.get("short") and c["short"] not in names:
                names.append(c["short"])
        follow = [f"Who can apply for {n}?" for n in names[:3]]
        return ConversationReply(kind, text, schemes=cards, suggested_questions=follow)

    occupation = p.get("primary_occupation")
    if not occupation:
        text = (
            "Tell me a little about yourself first. Complete your profile with your "
            "location, age and occupation, and I'll suggest schemes that fit you."
        )
    else:
        text = (
            f"I don't yet have verified official scheme documents for {occupation.lower()}s, "
            "and I won't guess. If you have a scheme's PDF from its official website, add it "
            "through Add Document and I'll answer your questions from it."
        )
    return ConversationReply(kind, text, suggested_questions=["What can you do?"])
