"""Who may see which document: the single rule, in one place.

    A signed-in user sees the documents they added, plus any document that
    nobody owns. Nobody ever sees a document another account added.
    Someone not signed in sees only documents that nobody owns.

Ownership is the ``user_documents`` table (created by ``api/auth.py``). Before
this module the rule was re-implemented per endpoint, and it disagreed with
itself: the Library listed only the user's documents, the Library's counters
counted everyone's, search and Ask searched everyone's, and an anonymous caller
could list any account's documents by passing ``?user_contact=``.

Every reader -- document routes, search, facets, Ask -- now asks this module.

A database without ``user_documents`` (the evaluation databases, which predate
accounts) has no owners, so everything in it is visible: exactly what those
databases have always served.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Set, Tuple

from fastapi import Request
from sqlalchemy import text

from backend.app.db.engine import connection

__all__ = [
    "can_modify",
    "can_see",
    "ownership_sql",
    "ownership_tracked",
    "viewer_contact",
    "hidden_document_ids",
]


def viewer_contact(request: Optional[Request]) -> str:
    """The signed-in contact, lower-cased, or ``""`` for an anonymous caller."""
    if request is None:
        return ""
    from backend.app.api.auth import get_current_user

    user = get_current_user(request)
    return (user.contact or "").strip().lower() if user is not None else ""


def ownership_tracked(conn) -> bool:
    """Whether this database records owners at all."""
    return conn.execute(text("SELECT to_regclass('public.user_documents')")).scalar() is not None


def ownership_sql(owner: str, *, alias: str = "d") -> Tuple[str, Dict[str, Any]]:
    """A ``WHERE`` fragment over ``documents <alias>`` implementing the rule.

    Only call it after ``ownership_tracked`` is true; the fragment references
    the table. Values are bound, never interpolated.
    """
    fragment = (
        f"(NOT EXISTS (SELECT 1 FROM user_documents ud_v "
        f"             WHERE ud_v.document_public_id = {alias}.public_id)"
        f" OR EXISTS (SELECT 1 FROM user_documents ud_o "
        f"             WHERE ud_o.document_public_id = {alias}.public_id "
        f"               AND LOWER(ud_o.user_contact) = :visibility_owner))"
    )
    # An empty owner can never match a stored contact, so an anonymous caller
    # gets exactly the ownerless documents.
    return fragment, {"visibility_owner": owner or ""}


def hidden_document_ids(owner: str, url: Optional[str] = None) -> Set[str]:
    """Documents this viewer must not see: owned, and not by them.

    Expressed as a deny-list rather than an allow-list on purpose: a document
    the ownership table has never heard of is visible (it is ownerless), so a
    reader never has to enumerate the whole collection to decide.
    """
    try:
        with connection(url) as conn:
            if not ownership_tracked(conn):
                return set()
            rows = conn.execute(
                text(
                    "SELECT document_public_id FROM user_documents "
                    "GROUP BY document_public_id "
                    "HAVING NOT bool_or(LOWER(user_contact) = :o)"
                ),
                {"o": owner or ""},
            ).fetchall()
    except Exception:  # noqa: BLE001 - no database, nothing is owned
        return set()
    return {str(row[0]) for row in rows}


def can_see(document_id: str, owner: str, url: Optional[str] = None) -> bool:
    return document_id not in hidden_document_ids(owner, url)


def can_modify(document_id: str, owner: str, url: Optional[str] = None) -> bool:
    """Delete rights: your own documents only. Ownerless ones need no owner."""
    with connection(url) as conn:
        if not ownership_tracked(conn):
            return True
        owners = {
            str(row[0]).lower()
            for row in conn.execute(
                text("SELECT user_contact FROM user_documents WHERE document_public_id = :d"),
                {"d": document_id},
            )
        }
    if not owners:
        return True
    return bool(owner) and owner in owners
