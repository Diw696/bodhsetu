"""The figure check: no number reaches the reader unless the sources contain it.

In policy answers the harmful hallucinations are figures: an income limit, a
stipend, a deadline, an age. They are also the ones that can be checked without
another model. Every number in a generated answer must appear in the evidence
the model was given (or in the user's own question). A sentence carrying a
figure that does not is removed, and the reader is told.

What this does not do: it cannot tell that a real figure was attached to the
wrong thing ("the limit is Rs 12,000" when 12,000 is the scholarship amount).
It catches invented and miscalculated numbers, not misread ones.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, List, Set

__all__ = ["FigureReport", "check_figures", "figures_in"]

_MARKER = re.compile(r"[\[【［]\s*S\s*\d+(?:\s*[,;]\s*S?\s*\d+)*\s*[\]】］]", re.IGNORECASE)
_FIGURE = re.compile(r"\d+(?:[,  ]\d{2,3})*(?:\.\d+)?")
#: "1. " or "2) " opening a line is list numbering, not a claim.
_LIST_MARKER = re.compile(r"^\s*(?:[-*•]\s*)?(?:\*\*)?\d{1,2}[.)]\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z*\"'(])")

_WORD_NUMBERS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9", "ten": "10", "eleven": "11",
    "twelve": "12", "thirteen": "13", "fourteen": "14", "fifteen": "15",
    "sixteen": "16", "seventeen": "17", "eighteen": "18", "nineteen": "19",
    "twenty": "20", "thirty": "30", "forty": "40", "fifty": "50",
    "sixty": "60", "seventy": "70", "eighty": "80", "ninety": "90",
}


def _canonical(figure: str) -> str:
    value = re.sub(r"[,  ]", "", figure)
    if "." in value:
        value = value.rstrip("0").rstrip(".")
    return value.lstrip("0") or "0"


#: "31.3.2020", "01-12-2018": three numbers, not a decimal and a year. A reply
#: that writes "31 March 2020" must match them.
_NUMERIC_DATE = re.compile(r"(?<![\d.])(\d{1,2})([./-])(\d{1,2})\2(\d{4}|\d{2})(?![\d])")


def figures_in(text: str) -> Set[str]:
    spaced = _NUMERIC_DATE.sub(r" \1 ; \3 ; \4 ", text or "")
    return {_canonical(m) for m in _FIGURE.findall(spaced)}


def _supported(sources: Iterable[str]) -> Set[str]:
    supported: Set[str] = set()
    for source in sources:
        supported |= figures_in(source)
        # PDF extraction breaks numbers apart ("45 7 banks", "1,\n998.7").
        supported |= figures_in(re.sub(r"(?<=[\d,.])\s+(?=[\d,.])", "", source or ""))
        for word in re.findall(r"[a-z]+", (source or "").lower()):
            if word in _WORD_NUMBERS:
                supported.add(_WORD_NUMBERS[word])
    return supported


@dataclass
class FigureReport:
    answer: str
    unsupported: List[str] = field(default_factory=list)
    removed_sentences: List[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.removed_sentences

    def to_dict(self):
        return {
            "unsupported_figures": list(self.unsupported),
            "removed_sentences": list(self.removed_sentences),
        }


def check_figures(answer: str, sources: Iterable[str]) -> FigureReport:
    """Remove every sentence of ``answer`` that states an unsupported figure.

    Args:
        answer: The model's text, source markers included.
        sources: Everything the answer was allowed to use: the context blocks
            as rendered, and the user's question.
    """
    allowed = _supported(sources)
    unsupported: List[str] = []
    removed: List[str] = []
    kept_lines: List[str] = []

    for line in (answer or "").split("\n"):
        if not line.strip():
            kept_lines.append(line)
            continue
        prefix_match = _LIST_MARKER.match(line)
        prefix = prefix_match.group(0) if prefix_match else ""
        kept = []
        for sentence in _SENTENCE_END.split(line[len(prefix):]):
            stated = figures_in(_MARKER.sub(" ", sentence))
            missing = sorted(stated - allowed)
            if missing:
                unsupported.extend(m for m in missing if m not in unsupported)
                removed.append(sentence.strip())
            else:
                kept.append(sentence)
        if kept:
            kept_lines.append(prefix + " ".join(kept))

    if not removed:
        return FigureReport(answer=answer)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).strip()
    return FigureReport(answer=text, unsupported=unsupported, removed_sentences=removed)
