"""Make a question searchable when it is misspelt or written in Hinglish.

Two rule-based steps, both of which only *add to* or tidy the search text. The
question the user typed is still what is displayed and answered.

* **Spelling.** A word the corpus has never seen is replaced by a corpus word
  only when the two are nearly identical ("scholorship" -> "scholarship"). The
  vocabulary is the documents' own, so a correction can only be a word that is
  really there, and the threshold is strict enough that "weather" does not
  become "whether".
* **Hinglish.** Romanised Hindi is recognised by its function words, and a
  small glossary of everyday policy vocabulary is translated. The English
  documents contain none of those words, so without this the keyword gate
  refuses a perfectly answerable question.

The glossary is general vocabulary, not a list of test questions. It is small
and it will miss things; a translation model would cover more, at the price of a
second model call per question. Devanagari input is not handled.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Collection, Dict, List, Tuple

__all__ = ["normalize_query", "NormalizedQuery", "SPELLING_CUTOFF"]

#: difflib ratio required before a correction is made.
SPELLING_CUTOFF = 0.88
_MIN_SPELL_LENGTH = 5

#: Words that mark a sentence as romanised Hindi. Two are required, so an
#: English question containing "me" or "to" is never treated as Hinglish.
_HINDI_MARKERS = frozenset(
    """ke ki ka ko me mein hai hain kya kaise kaun kab kahan kitna kitni kitne
    liye lie chahiye chaiye milta milti milega milegi sakta sakti sakte karne
    karna kare karein karen mera meri mere apna apni apne paas wala wali nahi
    nahin aur se par bhi koi kuch agar toh yeh woh kyun karu""".split()
)

#: Multi-word phrases first, so "har mahine" is not read word by word.
_PHRASES: Tuple[Tuple[str, str], ...] = (
    ("har mahine", "every month monthly"),
    ("har saal", "every year per annum"),
    ("saal ka", "per year annual"),
    ("mahine ka", "per month monthly"),
    ("ke khilaf", "against complaint"),
    ("apply kar sakta", "eligible apply"),
    ("apply kar sakti", "eligible apply"),
    ("apne paas", "retain keep"),
    ("aakhri tareekh", "last date deadline"),
)

_GLOSSARY: Dict[str, str] = {
    "kitna": "how much", "kitni": "how much", "kitne": "how many",
    "paisa": "money amount", "paise": "money amount", "rupaye": "rupees",
    "mahina": "month", "mahine": "month", "saal": "year", "din": "days",
    "umar": "age", "umr": "age", "aay": "income", "amdani": "income",
    "kamai": "income", "parivar": "family", "yojana": "scheme",
    "chhatravritti": "scholarship", "padhai": "study", "vidyarthi": "student",
    "shikayat": "complaint grievance", "kahan": "where", "kaun": "who eligible",
    "kab": "when", "kaise": "how", "milta": "receive", "milti": "receive",
    "milega": "receive", "milegi": "receive", "rakh": "retain keep",
    "wapas": "refund return", "lautana": "return refund",
    "dastavej": "documents", "kagaz": "documents", "naukri": "job employment",
    "sarkari": "government", "sarkar": "government", "kisan": "kisan farmer",
    "bima": "insurance", "karz": "loan credit", "byaj": "interest",
    "chahiye": "required", "chaiye": "required", "patrata": "eligibility",
    "labh": "benefit", "avedan": "application apply", "niyam": "rules",
    "suraksha": "safety", "adhikar": "rights entitled", "pariksha": "examination",
    "parinam": "result", "upasthiti": "attendance",
}

_WORD = re.compile(r"[A-Za-z0-9.%₹,'-]+")


@dataclass
class NormalizedQuery:
    """What to search for, and what was changed to get there."""

    original: str
    #: The tidied question: corrected and, for Hinglish, translated.
    text: str
    corrections: List[Tuple[str, str]] = field(default_factory=list)
    hinglish: bool = False

    @property
    def changed(self) -> bool:
        return self.text != self.original

    @property
    def search_text(self) -> str:
        """The original plus the tidied form: nothing the user typed is lost."""
        return f"{self.original} {self.text}" if self.changed else self.original

    def to_dict(self) -> Dict[str, object]:
        return {
            "hinglish": self.hinglish,
            "corrections": [{"from": a, "to": b} for a, b in self.corrections],
            "searched_as": self.text if self.changed else None,
        }


def _is_hinglish(words: List[str]) -> bool:
    return len({w for w in words if w in _HINDI_MARKERS}) >= 2


def normalize_query(question: str, vocabulary: Collection[str] = ()) -> NormalizedQuery:
    """Correct spelling against ``vocabulary`` and translate Hinglish."""
    result = NormalizedQuery(original=question, text=question)
    lowered = [w.lower().strip(".,'-") for w in _WORD.findall(question or "")]
    result.hinglish = _is_hinglish(lowered)

    working = question
    if result.hinglish:
        for phrase, meaning in _PHRASES:
            working = re.sub(rf"\b{phrase}\b", meaning, working, flags=re.IGNORECASE)

    vocab = set(vocabulary)
    by_initial: Dict[str, List[str]] = {}
    if vocab:
        for term in vocab:
            if len(term) >= 4 and term.isalpha():
                by_initial.setdefault(term[0], []).append(term)

    def replace_word(match: "re.Match[str]") -> str:
        word = match.group(0)
        key = word.lower()
        if result.hinglish:
            if key in _GLOSSARY:
                return _GLOSSARY[key]
            if key in _HINDI_MARKERS:
                return " "
        if (
            len(key) >= _MIN_SPELL_LENGTH
            and key.isalpha()
            and vocab
            and key not in vocab
            and key + "s" not in vocab
            and key.rstrip("s") not in vocab
        ):
            close = difflib.get_close_matches(
                key, by_initial.get(key[0], []), n=1, cutoff=SPELLING_CUTOFF
            )
            if close:
                result.corrections.append((word, close[0]))
                return close[0]
        return word

    working = re.sub(r"[A-Za-z]+", replace_word, working)
    result.text = " ".join(working.split())
    return result
