"""The Policy Impact pipeline, end to end, for one version pair and one account.

    verified change rows (Compare)            comparison/api.collect_comparison
      -> Change Impact Extractor               impact/extractor.py   (rules; model only for untyped rows)
      -> Affected Group Identifier             impact/lexicon.py
      -> User Profile Matcher + Assessor       impact/assessor.py    (no model)
      -> Evidence verification                 quotes re-checked against the clause and its page evidence
      -> Personalised explainer (optional)     impact/explainer.py

Extractions are cached per (pair, extractor version) and reused by every
account. Assessments are cached per account and recomputed whenever the hash
of their inputs -- extraction, profile, confirmed facts, rules version --
changes, so a stale verdict is never served.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from sqlalchemy import text

from backend.app.impact.assessor import ASSESSOR_VERSION, Person, assess, inputs_hash
from backend.app.impact.extractor import EXTRACTOR_VERSION, extract_impact, label_with_model, scheme_audience
from backend.app.impact.repository import ImpactStore
from backend.app.impact.schemas import ChangeImpact, ImpactAssessment, VERDICTS

logger = logging.getLogger("niyamsetu.impact")

__all__ = ["ImpactService", "ImpactNotFound", "summarise_verdicts", "MAX_MODEL_ROWS"]

#: At most this many untyped rows per pair are sent to the model for labelling.
MAX_MODEL_ROWS = int(os.environ.get("NIYAMSETU_IMPACT_MODEL_ROWS", "6") or 6)


#: Categories whose meaning a model may help type. Never pure wording or references.
_MODEL_CATEGORIES = {"New provision", "Removed provision", "Numbers", "Obligations", "Money",
                     "Percentages and limits", "Time periods"}


class ImpactNotFound(LookupError):
    """The pair does not exist, or belongs to another account (reported the same way)."""


def summarise_verdicts(assessments: Sequence[ImpactAssessment]) -> Dict[str, int]:
    counts = {v: 0 for v in VERDICTS}
    for a in assessments:
        counts[a.verdict] += 1
    return counts


class ImpactService:
    def __init__(self, url: Optional[str], comparison_service: Any, *, store: Optional[ImpactStore] = None,
                 provider: Any = None) -> None:
        self.url = url
        self.comparison = comparison_service
        self.store = store or ImpactStore(url)
        self.provider = provider
        self.usage = {"llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
        self.timings: Dict[str, float] = {}

    # ------------------------------------------------------------ helpers

    def _documents_of(self, *version_ids: str) -> Dict[str, str]:
        from backend.app.db.engine import connection

        with connection(self.url) as conn:
            rows = conn.execute(
                text("SELECT v.public_id, d.public_id FROM document_versions v JOIN documents d ON d.id = v.document_id "
                     "WHERE v.public_id = ANY(:ids)"), {"ids": list(version_ids)}).all()
        return {r[0]: r[1] for r in rows}

    def check_visible(self, base: str, compare: str, hidden: Set[str]) -> str:
        docs = self._documents_of(base, compare)
        if base not in docs or compare not in docs:
            raise ImpactNotFound("No such version.")
        if docs[base] in hidden or docs[compare] in hidden:
            raise ImpactNotFound("No such version.")
        return docs[compare]

    # ------------------------------------------------------------ extract

    def pair_impacts(self, base: str, compare: str, *, hidden: Set[str] = frozenset(),
                     refresh: bool = False) -> Tuple[List[ChangeImpact], Dict[str, Any]]:
        """Every verified change of the pair, with its impact. Cached by extractor version."""
        started = time.perf_counter()
        document_id = self.check_visible(base, compare, set(hidden))
        if not refresh:
            cached = self.store.impacts(base, compare, EXTRACTOR_VERSION)
            if cached:
                self.timings["extract_ms"] = round((time.perf_counter() - started) * 1000, 1)
                return cached, {"cached": True, "document_id": document_id}
        from backend.app.comparison.api import collect_comparison

        table, base_v, target_v, warnings, items = collect_comparison(self.comparison, base, compare,
                                                                       hidden=set(hidden))
        by_change = {i.get("change_id"): i for i in items}
        groups = scheme_audience(
            f"{(i.get('old') or {}).get('text') or ''} {(i.get('new') or {}).get('text') or ''}" for i in items)
        impacts: List[ChangeImpact] = []
        for row in table["rows"]:
            item = by_change.get(row.get("change_id"))
            if item is None:
                continue
            impacts.append(extract_impact(row, item, base_version_id=base_v["version_id"],
                                          compare_version_id=target_v["version_id"],
                                          document_id=target_v["document_id"], scheme_groups=groups))
        impacts = self._label_untyped(impacts)
        self.store.save_impacts(impacts)
        self.timings["extract_ms"] = round((time.perf_counter() - started) * 1000, 1)
        return impacts, {"cached": False, "document_id": document_id, "warnings": warnings,
                         "base_version": base_v, "compare_version": target_v, "rejected": len(table["rejected"])}

    def _label_untyped(self, impacts: List[ChangeImpact]) -> List[ChangeImpact]:
        mode = os.environ.get("NIYAMSETU_IMPACT_MODEL", "auto").strip().lower()
        if self.provider is None or mode == "off":
            return impacts
        budget = MAX_MODEL_ROWS
        out = []
        for impact in impacts:
            # Only substantive rows: asked about a reworded sentence, a model reads
            # meaning into formatting (measured: "self declaration" -> "self-declaration"
            # was labelled an eligibility expansion).
            wanted = (impact.change_type == "OTHER" or impact.direction == "UNCERTAIN") \
                and impact.tier in ("important", "needs_review") and not impact.uncertain_match \
                and impact.category in _MODEL_CATEGORIES
            if wanted and budget > 0:
                impact, usage = label_with_model(impact, self.provider)
                budget -= 1
                for k in self.usage:
                    self.usage[k] += usage.get(k, 0)
            out.append(impact)
        return out

    # ------------------------------------------------------------- assess

    def assess_pair(self, contact: str, person: Person, base: str, compare: str, *,
                    hidden: Set[str] = frozenset()) -> Tuple[List[ChangeImpact], List[ImpactAssessment], Dict[str, Any]]:
        impacts, meta = self.pair_impacts(base, compare, hidden=hidden)
        started = time.perf_counter()
        stored = self.store.assessments(contact, base, compare) if contact else {}
        out: List[ImpactAssessment] = []
        fresh: List[ImpactAssessment] = []
        reused = 0
        for impact in impacts:
            groups = impact.scheme_groups
            previous = stored.get(impact.row_id)
            if previous and previous[0].inputs_hash == inputs_hash(impact, person) \
                    and previous[0].assessment_version == ASSESSOR_VERSION:
                a = previous[0].model_copy(update={"dismissed": previous[1]})
                reused += 1
            else:
                a = assess(impact, person, scheme_groups=groups)
                a.dismissed = bool(previous and previous[1])
                fresh.append(a)
            out.append(a)
        if contact:
            self.store.save_assessments(contact, fresh)
        self.timings["assess_ms"] = round((time.perf_counter() - started) * 1000, 1)
        # Evidence check: no relevance claim may rest on an unverified passage.
        from backend.app.impact.pipeline import evidence_gate

        gate_started = time.perf_counter()
        out, gate = evidence_gate(list(zip(impacts, out)))
        self.timings["evidence_ms"] = round((time.perf_counter() - gate_started) * 1000, 1)
        meta.update({"reused_assessments": reused, "new_assessments": len(fresh), "evidence_check": gate})
        return impacts, out, meta

    # ------------------------------------------------------------ briefing

    def latest_pairs(self, hidden: Set[str], limit: int = 8) -> List[Dict[str, Any]]:
        """For every visible document with two versions, its newest consecutive pair."""
        options = self.comparison.options(include_single_version=False)
        pairs = []
        for doc in options.get("documents", []):
            if doc.get("document_id") in hidden:
                continue
            pair = next((p for p in doc.get("pairs") or [] if p.get("consecutive")), None)
            if pair:
                pairs.append({"document_id": doc["document_id"], "title": doc.get("title"), **pair})
        return pairs[:limit]


def relevant(assessments: Sequence[ImpactAssessment]) -> List[ImpactAssessment]:
    """What deserves a person's attention: direct or possible, not dismissed."""
    return [a for a in assessments if a.verdict in ("DIRECT_IMPACT", "POSSIBLE_IMPACT") and not a.dismissed]


def missing_summary(assessments: Sequence[ImpactAssessment]) -> List[Dict[str, Any]]:
    """Each missing fact once, with how many changes it would help decide."""
    seen: Dict[str, Dict[str, Any]] = {}
    for a in assessments:
        if a.verdict != "POSSIBLE_IMPACT" or a.dismissed:
            continue
        for m in a.missing_facts:
            entry = seen.setdefault(m["key"], {**m, "changes": 0})
            entry["changes"] += 1
    return sorted(seen.values(), key=lambda m: -m["changes"])
