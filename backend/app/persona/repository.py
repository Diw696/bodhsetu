"""Per-account storage of facts. Every statement filters on the account."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import text

from backend.app.db.engine import connection, transaction

__all__ = ["FactStore"]


class FactStore:
    """Facts for one database. A subclass or fake replaces it in tests."""

    def __init__(self, url: Optional[str] = None) -> None:
        self._url = url

    def list(self, contact: str) -> List[Dict[str, Any]]:
        with connection(self._url) as conn:
            rows = conn.execute(
                text("SELECT fact_key, status, value, source, said, updated_at FROM user_facts "
                     "WHERE user_contact = :c ORDER BY fact_key, status"),
                {"c": contact},
            ).mappings().all()
        return [dict(row) for row in rows]

    def confirmed(self, contact: str) -> Dict[str, str]:
        return {r["fact_key"]: r["value"] for r in self.list(contact) if r["status"] == "confirmed"}

    def propose(self, contact: str, key: str, value: str, said: str) -> bool:
        """Hold a fact for confirmation. False if it is already confirmed as is."""
        with transaction(self._url) as conn:
            same = conn.execute(
                text("SELECT 1 FROM user_facts WHERE user_contact=:c AND fact_key=:k "
                     "AND status='confirmed' AND value=:v"),
                {"c": contact, "k": key, "v": value},
            ).first()
            if same:
                return False
            conn.execute(
                text("INSERT INTO user_facts (user_contact, fact_key, status, value, source, said) "
                     "VALUES (:c, :k, 'proposed', :v, 'chat', :s) "
                     "ON CONFLICT (user_contact, fact_key, status) DO UPDATE "
                     "SET value = EXCLUDED.value, said = EXCLUDED.said, updated_at = now()"),
                {"c": contact, "k": key, "v": value, "s": said},
            )
        return True

    def confirm(self, contact: str, key: str, value: str, *, source: str, said: Optional[str] = None) -> None:
        with transaction(self._url) as conn:
            conn.execute(
                text("DELETE FROM user_facts WHERE user_contact=:c AND fact_key=:k AND status='proposed'"),
                {"c": contact, "k": key},
            )
            conn.execute(
                text("INSERT INTO user_facts (user_contact, fact_key, status, value, source, said) "
                     "VALUES (:c, :k, 'confirmed', :v, :src, :s) "
                     "ON CONFLICT (user_contact, fact_key, status) DO UPDATE "
                     "SET value = EXCLUDED.value, source = EXCLUDED.source, "
                     "said = EXCLUDED.said, updated_at = now()"),
                {"c": contact, "k": key, "v": value, "src": source, "s": said},
            )

    def delete(self, contact: str, key: str, status: Optional[str] = None) -> int:
        sql = "DELETE FROM user_facts WHERE user_contact=:c AND fact_key=:k"
        params = {"c": contact, "k": key}
        if status:
            sql += " AND status=:s"
            params["s"] = status
        with transaction(self._url) as conn:
            return conn.execute(text(sql), params).rowcount

    def delete_all(self, contact: str) -> int:
        with transaction(self._url) as conn:
            return conn.execute(
                text("DELETE FROM user_facts WHERE user_contact=:c"), {"c": contact}
            ).rowcount
