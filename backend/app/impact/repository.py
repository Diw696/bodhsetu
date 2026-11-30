"""Storage for extractions (per version pair) and assessments (per account).

Every query is parameterised and every read of an assessment is filtered by
the account it belongs to. If migration 0004 has not been applied, ``ready``
is False and the service computes without storing rather than failing.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import text

from backend.app.db.engine import connection
from backend.app.impact.schemas import ChangeImpact, ImpactAssessment

logger = logging.getLogger("niyamsetu.impact.store")

__all__ = ["ImpactStore"]


class ImpactStore:
    def __init__(self, url: Optional[str] = None) -> None:
        self.url = url
        self._ready: Optional[bool] = None

    @property
    def ready(self) -> bool:
        if self._ready is None:
            try:
                with connection(self.url) as conn:
                    self._ready = conn.execute(
                        text("SELECT to_regclass('public.impact_assessments') IS NOT NULL")).scalar() is True
            except Exception:  # noqa: BLE001
                self._ready = False
            if not self._ready:
                logger.warning("impact tables missing: run migration 0004 to store assessments")
        return bool(self._ready)

    # -------------------------------------------------------------- impacts

    def impacts(self, base: str, compare: str, version: str) -> List[ChangeImpact]:
        if not self.ready:
            return []
        with connection(self.url) as conn:
            rows = conn.execute(
                text("SELECT impact FROM change_impacts WHERE base_version_id=:b AND compare_version_id=:c "
                     "AND extractor_version=:v ORDER BY id"), {"b": base, "c": compare, "v": version}).scalars().all()
        return [ChangeImpact.model_validate(r) for r in rows]

    def save_impacts(self, impacts: Sequence[ChangeImpact]) -> None:
        if not self.ready or not impacts:
            return
        with connection(self.url) as conn:
            for impact in impacts:
                conn.execute(
                    text("INSERT INTO change_impacts (base_version_id, compare_version_id, row_id, extractor_version, impact) "
                         "VALUES (:b, :c, :r, :v, CAST(:j AS JSONB)) "
                         "ON CONFLICT (base_version_id, compare_version_id, row_id, extractor_version) "
                         "DO UPDATE SET impact = EXCLUDED.impact, created_at = now()"),
                    {"b": impact.base_version_id, "c": impact.compare_version_id, "r": impact.row_id,
                     "v": impact.extractor_version, "j": impact.model_dump_json()})
            conn.commit()

    def drop_impacts(self, base: str, compare: str) -> int:
        if not self.ready:
            return 0
        with connection(self.url) as conn:
            n = conn.execute(text("DELETE FROM change_impacts WHERE base_version_id=:b AND compare_version_id=:c"),
                             {"b": base, "c": compare}).rowcount
            conn.commit()
        return n

    # ---------------------------------------------------------- assessments

    def assessments(self, contact: str, base: str, compare: str) -> Dict[str, Tuple[ImpactAssessment, bool]]:
        if not self.ready or not contact:
            return {}
        with connection(self.url) as conn:
            rows = conn.execute(
                text("SELECT row_id, assessment, dismissed_at FROM impact_assessments "
                     "WHERE user_contact=:u AND base_version_id=:b AND compare_version_id=:c"),
                {"u": contact, "b": base, "c": compare}).mappings().all()
        return {r["row_id"]: (ImpactAssessment.model_validate(r["assessment"]), r["dismissed_at"] is not None)
                for r in rows}

    def save_assessments(self, contact: str, assessments: Sequence[ImpactAssessment]) -> int:
        """Upsert; a row whose inputs are unchanged is left alone (idempotent)."""
        if not self.ready or not contact or not assessments:
            return 0
        written = 0
        with connection(self.url) as conn:
            for a in assessments:
                written += conn.execute(
                    text("INSERT INTO impact_assessments (user_contact, document_id, base_version_id, "
                         "compare_version_id, row_id, verdict, assessment, inputs_hash, assessment_version) "
                         "VALUES (:u, :d, :b, :c, :r, :verdict, CAST(:j AS JSONB), :h, :av) "
                         "ON CONFLICT (user_contact, base_version_id, compare_version_id, row_id) DO UPDATE SET "
                         "verdict = EXCLUDED.verdict, assessment = EXCLUDED.assessment, "
                         "inputs_hash = EXCLUDED.inputs_hash, assessment_version = EXCLUDED.assessment_version, "
                         "assessed_at = now() "
                         "WHERE impact_assessments.inputs_hash <> EXCLUDED.inputs_hash"),
                    {"u": contact, "d": a.document_id, "b": a.base_version_id, "c": a.compare_version_id,
                     "r": a.row_id, "verdict": a.verdict, "j": a.model_dump_json(exclude={"dismissed"}),
                     "h": a.inputs_hash, "av": a.assessment_version}).rowcount
            conn.commit()
        return written

    def dismiss(self, contact: str, base: str, compare: str, row_id: str, dismissed: bool = True) -> bool:
        if not self.ready:
            return False
        with connection(self.url) as conn:
            n = conn.execute(
                text("UPDATE impact_assessments SET dismissed_at = CASE WHEN :d THEN now() ELSE NULL END "
                     "WHERE user_contact=:u AND base_version_id=:b AND compare_version_id=:c AND row_id=:r"),
                {"d": dismissed, "u": contact, "b": base, "c": compare, "r": row_id}).rowcount
            conn.commit()
        return n > 0

    def invalidate_user(self, contact: str) -> int:
        """Forget every assessment of one account (they are recomputed on next view)."""
        if not self.ready or not contact:
            return 0
        with connection(self.url) as conn:
            n = conn.execute(text("DELETE FROM impact_assessments WHERE user_contact=:u"), {"u": contact}).rowcount
            conn.commit()
        return n

    def counts(self, contact: str) -> Dict[str, int]:
        if not self.ready or not contact:
            return {}
        with connection(self.url) as conn:
            rows = conn.execute(
                text("SELECT verdict, count(*) FROM impact_assessments WHERE user_contact=:u "
                     "AND dismissed_at IS NULL GROUP BY verdict"), {"u": contact}).all()
        return {r[0]: int(r[1]) for r in rows}


def _json(value: Any) -> str:
    return json.dumps(value, default=str)
