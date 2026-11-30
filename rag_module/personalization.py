"""Personalising Ask from the profile the user filled in at sign-up.

The design in one sentence: **the profile steers *what is looked up* and *how
the answer is framed*; it is never a source of facts.**

A user who says they are a farmer from Punjab has told us what to search for
and whom to address. They have not told us what any policy says. So:

1. **Retrieval** — for a *personal* question ("what is best for me", "can I
   get a loan") the profile's occupation, age band, education and income band
   are appended to the *search* query as policy vocabulary ("agriculture",
   "crop loan", "education loan"...). A vague question then retrieves clauses
   relevant to this person instead of the corpus average.
2. **Generation** — the profile is handed to the model as a labelled block
   that the system prompt says is context only. The model may use it to pick
   which extracts matter and to address the reader, but every statement of
   policy must still come from an extract and carry a ``[S…]`` marker. A
   profile line is never citable, so it can never be passed off as evidence.
3. **Privacy** — only coarse, user-chosen fields are used. The name, contact
   number and password hash never leave the database for this feature.

No vector store or memory service is needed: the profile is one small row the
application already stores in ``app_users``. Reading it per request is cheaper
and more auditable than copying it into a second store that could go stale.
"""

from __future__ import annotations

import re
from typing import Dict, List, Mapping, Optional

__all__ = [
    "PROFILE_FIELDS",
    "clean_profile",
    "describe_profile",
    "expand_query",
    "is_personal_question",
    "profile_prompt_block",
    "strip_intent_words",
    "topic_terms",
    "anchor_terms",
    "occupation_key",
    "OCCUPATION_KEYS",
    "is_pure_intent_question",
]

#: The only profile fields Ask will ever use, in display order. Deliberately
#: excludes name and contact: they carry no policy relevance and would only
#: widen what is sent to an external model.
PROFILE_FIELDS = (
    "state",
    "district",
    "residence_area",
    "age_group",
    "primary_occupation",
    "highest_education",
    "education_status",
    "annual_income",
)

#: Values a user picks to say "no answer". Treated as absent, never as data.
_NON_ANSWERS = {"", "other", "prefer not to say", "not applicable", "select"}

_MAX_VALUE_CHARS = 80

#: Questions that are about the asker rather than about a document. Anything
#: here triggers profile-aware retrieval; a plain factual question ("which bank
#: is the lead bank for Old Delhi") is searched exactly as typed.
_PERSONAL_RE = re.compile(
    r"\b(i|i'm|im|i've|ive|me|my|mine|myself|for me|for us|our|we|"
    r"best|suitable|suits?|eligible|eligibility|qualif(?:y|ies)|"
    r"recommend(?:ed|ation)?s?|benefits?|help|support|schemes?|"
    r"improve|apply|applicable)\b",
    re.IGNORECASE,
)

#: Occupation -> the vocabulary that policy documents use for that person.
#: Matched on the lower-cased stored value, so "Farmer (कृषक)" still hits.
_OCCUPATION_TERMS = (
    ("farmer", "agriculture farmer crop loan kisan credit priority sector"),
    ("student", "education loan scholarship student interest subsidy"),
    ("salaried", "salaried employee personal loan home loan savings pension"),
    ("daily-wage", "daily wage worker small borrower microfinance insurance"),
    ("daily wage", "daily wage worker small borrower microfinance insurance"),
    ("self-employed", "self-employed business MSME micro small enterprise credit loan"),
    ("business", "business MSME micro small enterprise credit loan"),
    ("homemaker", "women self help group small loan savings insurance"),
    ("job seeker", "unemployed youth skill training self-employment loan"),
    ("retired", "senior citizen pension deposit interest insurance"),
)

#: What the user is asking for, whatever their profile, mapped to document
#: vocabulary. "Improve my salary" is not how a circular phrases anything.
_INTENT_TERMS = (
    (r"\b(salary|income|earn|earning|earnings|money|livelihood|wage|wages)\b",
     "income credit loan interest subvention scheme"),
    (r"\b(job|employment|work|career)\b", "employment self-employment skill credit"),
    (r"\b(govt|government|sarkari)\b.*\b(help|support|aid)\b|\b(help|support|aid)\b",
     "assistance scheme subsidy support"),
    (r"\b(save|saving|savings|invest|investment)\b", "deposit savings interest insurance"),
    (r"\b(insurance|insure|cover)\b", "insurance policy cover claim"),
    (r"\b(loan|borrow|credit|finance)\b", "loan credit interest eligibility"),
    (r"\b(business|start-?up|enterprise)\b", "MSME enterprise credit loan"),
)

_AGE_TERMS = {
    "under 18": "minor",
    "above 60": "senior citizen",
    "41–60": "",
    "26–40": "youth",
    "18–25": "youth young",
}

_INCOME_TERMS = {
    "below ₹1 lakh": "low income weaker section",
    "₹1–2.5 lakh": "low income weaker section",
}


#: Dropdown value (lower-cased, matched by substring) -> occupation key. Order
#: matters: "self-employed / business owner" must not fall into "employed".
_OCCUPATION_KEYS = (
    ("farmer", "farmer"),
    ("student", "student"),
    ("self-employed", "self_employed"),
    ("business", "self_employed"),
    ("salaried", "salaried"),
    ("daily-wage", "daily_wage"),
    ("daily wage", "daily_wage"),
    ("homemaker", "homemaker"),
    ("job seeker", "job_seeker"),
    ("retired", "retired"),
)

OCCUPATION_KEYS = (
    "farmer", "student", "salaried", "daily_wage", "self_employed",
    "homemaker", "job_seeker", "retired", "general",
)


def occupation_key(profile: Optional[Mapping[str, object]]) -> str:
    """The profile's occupation as one stable key; ``general`` when unknown.

    "Farmer (कृषक)" -> ``farmer``; "Daily-wage worker (दैनिक वेतनभोगी)" ->
    ``daily_wage``. "Other" and "Prefer not to say" are non-answers and are
    removed by ``clean_profile``, so they -- and a missing profile -- give
    ``general``.
    """
    occupation = clean_profile(profile).get("primary_occupation", "").lower()
    for needle, key in _OCCUPATION_KEYS:
        if needle in occupation:
            return key
    return "general"


def clean_profile(raw: Optional[Mapping[str, object]]) -> Dict[str, str]:
    """Keep only usable, known profile fields.

    Drops unknown keys (so a caller cannot smuggle a name or a free-text
    instruction in), blanks, "Prefer not to say"-style non-answers, and
    anything absurdly long. The result is safe to place in a prompt.
    """
    if not raw:
        return {}
    cleaned: Dict[str, str] = {}
    for key in PROFILE_FIELDS:
        value = raw.get(key)
        if value is None:
            continue
        text = " ".join(str(value).split())
        if not text or text.lower() in _NON_ANSWERS:
            continue
        # A value is a menu choice, so it has no business containing newlines
        # or being long: that is how prompt text would get in.
        cleaned[key] = text[:_MAX_VALUE_CHARS]
    return cleaned


def is_personal_question(question: str) -> bool:
    """Whether the question is about the asker, so the profile is relevant."""
    return bool(_PERSONAL_RE.search(question or ""))


def expand_query(question: str, profile: Mapping[str, str]) -> str:
    """The text to *search* with. The question shown and answered is unchanged.

    Returns the question untouched when there is no profile or the question is
    not personal. Otherwise appends policy vocabulary derived from the intent
    and the profile. Rule-based on purpose: it is deterministic, free, costs no
    extra model call, and a reader can see exactly why a clause was retrieved.
    """
    profile = clean_profile(profile)
    if not profile or not is_personal_question(question):
        return question
    # A question that names its own topic ("who is excluded from PM-KISAN?")
    # is searched as typed: appending "agriculture crop loan Rajasthan" to it
    # drowned the words that mattered and retrieved the wrong clauses. The
    # profile still frames the answer; it just stops steering the search.
    if strip_intent_words(question):
        return question

    extra: List[str] = []
    lowered = question.lower()
    for pattern, terms in _INTENT_TERMS:
        if re.search(pattern, lowered):
            extra.append(terms)

    occupation = profile.get("primary_occupation", "").lower()
    for needle, terms in _OCCUPATION_TERMS:
        if needle in occupation:
            extra.append(terms)
            break

    age = _AGE_TERMS.get(profile.get("age_group", "").lower())
    if age:
        extra.append(age)
    income = _INCOME_TERMS.get(profile.get("annual_income", "").lower())
    if income:
        extra.append(income)

    education = profile.get("highest_education", "").lower()
    if profile.get("education_status", "").lower() in {
        "currently studying",
        "looking for further education",
    } or "student" in occupation:
        extra.append("education loan scholarship")
    elif education and "no formal" in education:
        extra.append("financial literacy small borrower")

    if profile.get("residence_area", "").lower().startswith("rural"):
        extra.append("rural")
    if profile.get("state"):
        extra.append(profile["state"])
    if profile.get("district"):
        extra.append(profile["district"])

    # De-duplicate words, keep order, and keep the original question first so
    # the user's own wording is still what BM25 weights most.
    seen = set()
    words: List[str] = []
    for chunk in extra:
        for word in chunk.split():
            key = word.lower()
            if key not in seen:
                seen.add(key)
                words.append(word)
    if not words:
        return question
    return f"{question.strip()} {' '.join(words)}"


#: Words that state *what the person wants*, not *what a document contains*.
#: No circular says "best" or "improve my salary", so counting them as
#: vocabulary the corpus must have would refuse exactly the question
#: personalisation exists for.
_INTENT_FILLER = {
    "best", "better", "good", "top", "help", "helps", "helpful", "support",
    "improve", "improving", "increase", "boost", "grow", "growth", "get",
    "give", "suggest", "suggestion", "suggestions", "recommend", "recommended",
    "recommendation", "recommendations", "explain", "tell", "show", "need",
    "needs", "want", "wants", "policy", "policies", "scheme", "schemes",
    "benefit", "benefits", "salary", "income", "earn", "earning", "money",
    "govt", "government", "sarkari", "myself", "yourself", "something",
    "anything", "options", "option", "available", "suitable", "eligible",
    # plain stopwords, so "what are the ... for you" leaves nothing behind
    "what", "which", "that", "this", "these", "those", "with", "from", "have",
    "your", "does", "would", "could", "should", "about", "into", "than", "then",
    "they", "them", "there", "their", "will", "shall", "also", "like", "some",
    "more", "most", "very", "much", "many", "make", "know", "find", "looking",
    "please", "kindly", "tell", "whats", "where", "when", "while", "other",
    # wanting a better life is intent, not a document topic
    "wage", "wages", "earnings", "livelihood", "opportunity", "opportunities",
    "career", "future", "life", "acc", "according", "accordingly", "person",
    "suit", "suits", "fit", "fits", "apply", "applicable",
}


def strip_intent_words(question: str) -> str:
    """The question without intent filler, for the sufficiency gate.

    Returns ``""`` when nothing distinctive is left ("what is best for me"),
    which tells the caller to gate on the profile-expanded search text instead.
    """
    kept = [
        w
        for w in re.findall(r"[A-Za-z][A-Za-z'-]+", question or "")
        if w.lower() not in _INTENT_FILLER and len(w) > 3
    ]
    return " ".join(kept)


def topic_terms(question: str, profile: Mapping[str, str]) -> str:
    """Policy vocabulary for an *external* search. Contains no personal data.

    Only what the person wants (intent) and what kind of person they are in
    policy terms (occupation) -- never their state, district, age or income,
    which are not needed to find a scheme and should not leave the server.
    Empty when the question is not personal or the profile has no occupation.
    """
    p = clean_profile(profile)
    if not p or not is_personal_question(question):
        return ""
    words: List[str] = []
    lowered = question.lower()
    for pattern, terms in _INTENT_TERMS:
        if re.search(pattern, lowered):
            words.extend(terms.split())
    occupation = p.get("primary_occupation", "").lower()
    for needle, terms in _OCCUPATION_TERMS:
        if needle in occupation:
            words.extend(terms.split())
            break
    seen, out = set(), []
    for w in words:
        if w.lower() not in seen:
            seen.add(w.lower())
            out.append(w)
    return " ".join(out)


#: What a document must mention to be about this kind of person at all.
_ANCHORS = {
    "farmer": {"farmer", "farmers", "agriculture", "agricultural", "crop", "crops",
               "kisan", "cultivator", "cultivators", "cultivation", "farm", "farming",
               "agri"},
    "student": {"student", "students", "education", "scholarship", "scholarships",
                "internship", "internships", "educational", "academic", "college",
                "university", "school"},
    "salaried": {"salaried", "employee", "employees", "salary", "provident", "pension",
                 "epf", "employer", "wages"},
    "daily_wage": {"unorganised", "unorganized", "labour", "labourer", "labourers",
                   "worker", "workers", "wage", "wages", "informal", "shram"},
    "self_employed": {"msme", "enterprise", "enterprises", "business", "businesses",
                      "entrepreneur", "entrepreneurs", "micro", "self-employed", "mudra"},
    "homemaker": {"women", "woman", "self-help", "shg", "shgs", "household", "mahila"},
    "job_seeker": {"job", "jobs", "employment", "unemployed", "skill", "skills",
                   "training", "internship", "apprentice", "apprenticeship", "youth"},
    "retired": {"pension", "pensioner", "pensioners", "senior", "elderly", "retired",
                "retirement", "aged"},
}


def anchor_terms(profile: Mapping[str, str]) -> set:
    """Words that mark a document as relevant to this person's occupation.

    Empty for ``general``: with no occupation there is nothing to contradict,
    so no stored document is ruled out as "about someone else".
    """
    return set(_ANCHORS.get(occupation_key(profile), set()))


def is_pure_intent_question(question: str) -> bool:
    """True when nothing but intent words remain ("best policies for me")."""
    return not strip_intent_words(question)


def describe_profile(profile: Mapping[str, str]) -> str:
    """One short human line, e.g. ``Farmer · 26–40 · Punjab``. Empty if no profile."""
    p = clean_profile(profile)
    place = ", ".join(x for x in (p.get("district"), p.get("state")) if x)
    parts = [p.get("primary_occupation"), p.get("age_group"), place or None]
    return " · ".join(x for x in parts if x)


_LABELS = {
    "state": "State",
    "district": "District",
    "residence_area": "Lives in",
    "age_group": "Age group",
    "primary_occupation": "Occupation",
    "highest_education": "Highest education",
    "education_status": "Education status",
    "annual_income": "Annual household income",
}


def profile_prompt_block(profile: Mapping[str, str]) -> str:
    """The labelled, context-only block placed in the model's prompt."""
    p = clean_profile(profile)
    if not p:
        return ""
    lines = [f"- {_LABELS[k]}: {p[k]}" for k in PROFILE_FIELDS if k in p]
    return "\n".join(lines)
