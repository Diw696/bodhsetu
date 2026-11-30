"""Storage for follows, runs and alerts. Account-scoped wherever it is read."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from sqlalchemy import text

from backend.app.db.engine import connection, transaction

__all__ = ["WatchStore"]


def _iso(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in row.items()}


class WatchStore:
    def __init__(self, url: Optional[str] = None) -> None:
        self.url = url

    def _rows(self, sql: str, **params: Any) -> List[Dict[str, Any]]:
        with connection(self.url) as conn:
            return [_iso(dict(r)) for r in conn.execute(text(sql), params).mappings().all()]

    def _write(self, sql: str, **params: Any) -> Any:
        with transaction(self.url) as conn:
            result = conn.execute(text(sql), params)
            return result.scalar() if result.returns_rows else result.rowcount

    # -- follows ----------------------------------------------------------
    def follow(self, contact: str, document_id: str) -> None:
        self._write("INSERT INTO watch_follows (user_contact, document_public_id) "
                    "VALUES (:c, :d) ON CONFLICT DO NOTHING", c=contact, d=document_id)

    def unfollow(self, contact: str, document_id: str) -> None:
        self._write("DELETE FROM watch_follows WHERE user_contact=:c AND document_public_id=:d",
                    c=contact, d=document_id)

    def follows(self, contact: str) -> List[Dict[str, Any]]:
        return self._rows("SELECT document_public_id, last_checked_at FROM watch_follows "
                          "WHERE user_contact=:c ORDER BY created_at DESC", c=contact)

    def followers(self, document_id: str) -> List[str]:
        return [r["user_contact"] for r in self._rows(
            "SELECT user_contact FROM watch_follows WHERE document_public_id=:d ORDER BY user_contact",
            d=document_id)]

    def all_followed(self) -> List[Dict[str, Any]]:
        return self._rows("SELECT document_public_id, min(user_contact) AS user_contact "
                          "FROM watch_follows GROUP BY document_public_id")

    def touch(self, document_id: str) -> None:
        self._write("UPDATE watch_follows SET last_checked_at = now() WHERE document_public_id=:d",
                    d=document_id)

    # -- runs -------------------------------------------------------------
    def create_run(self, contact: str, document_id: str, trigger: str) -> int:
        return int(self._write(
            "INSERT INTO watch_runs (user_contact, document_public_id, trigger, status) "
            "VALUES (:c, :d, :t, 'running') RETURNING id", c=contact, d=document_id, t=trigger))

    def record_run(self, run_id: int, steps: List[Dict[str, Any]], status: str,
                   result: Dict[str, Any]) -> None:
        self._write(
            "UPDATE watch_runs SET steps = CAST(:s AS JSONB), status = :st, "
            "result = CAST(:r AS JSONB), "
            "finished_at = CASE WHEN :st = 'running' THEN NULL ELSE now() END WHERE id = :i",
            s=json.dumps(steps, default=str), st=status, r=json.dumps(result, default=str), i=run_id)

    def run(self, contact: str, run_id: int) -> Optional[Dict[str, Any]]:
        rows = self._rows("SELECT id, document_public_id, trigger, status, steps, result, "
                          "started_at, finished_at FROM watch_runs WHERE id=:i AND user_contact=:c",
                          i=run_id, c=contact)
        return rows[0] if rows else None

    def runs(self, contact: str, limit: int = 8) -> List[Dict[str, Any]]:
        return self._rows("SELECT id, document_public_id, trigger, status, steps, result, "
                          "started_at, finished_at FROM watch_runs WHERE user_contact=:c "
                          "ORDER BY id DESC LIMIT :n", c=contact, n=limit)

    # -- alerts -----------------------------------------------------------
    def add_alert(self, contact: str, document_id: str, old_id: str, new_id: str,
                  headline: str, body: Dict[str, Any]) -> bool:
        created = self._write(
            "INSERT INTO watch_alerts (user_contact, document_public_id, base_version_id, "
            "new_version_id, headline, body) VALUES (:c, :d, :o, :n, :h, CAST(:b AS JSONB)) "
            "ON CONFLICT (user_contact, base_version_id, new_version_id) DO NOTHING RETURNING id",
            c=contact, d=document_id, o=old_id, n=new_id, h=headline[:500],
            b=json.dumps(body, default=str))
        return created is not None

    def alerts(self, contact: str, limit: int = 20) -> List[Dict[str, Any]]:
        return self._rows("SELECT id, document_public_id, base_version_id, new_version_id, headline, "
                          "body, created_at, read_at FROM watch_alerts WHERE user_contact=:c "
                          "ORDER BY id DESC LIMIT :n", c=contact, n=limit)

    def mark_read(self, contact: str, alert_id: int) -> bool:
        return bool(self._write("UPDATE watch_alerts SET read_at = now() "
                                "WHERE id=:i AND user_contact=:c AND read_at IS NULL",
                                i=alert_id, c=contact))
