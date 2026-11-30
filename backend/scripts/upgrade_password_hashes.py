"""Protect what an older database holds about sign-in. Back up first.

    python -m backend.scripts.upgrade_password_hashes            # report only
    python -m backend.scripts.upgrade_password_hashes --apply

Old unsalted password hashes are wrapped in salted scrypt, and session tokens
stored as they were issued are replaced by their fingerprints. No password
changes, no account is locked out and nobody is signed out: each user signs in
with the same password as before, and their hash is then stored in the current
format. Safe to run twice. Each table is updated in one transaction. No hash or
token is printed.
"""

from __future__ import annotations

import argparse
from typing import Optional, Sequence

from sqlalchemy import text

from backend.app.api.auth import session_digest
from backend.app.api.passwords import is_legacy_hash, wrap_legacy_hash
from backend.app.db.config import database_url, load_dotenv
from backend.app.db.engine import transaction


def upgrade(url: Optional[str] = None, *, apply: bool = False) -> dict:
    with transaction(url) as conn:
        rows = conn.execute(text("SELECT id, password_hash FROM app_users ORDER BY id FOR UPDATE")).all()
        legacy = [row for row in rows if is_legacy_hash(row.password_hash)]
        if apply:
            for row in legacy:
                conn.execute(
                    text("UPDATE app_users SET password_hash = :h WHERE id = :i"),
                    {"h": wrap_legacy_hash(row.password_hash), "i": row.id},
                )
    return {"accounts": len(rows), "legacy": len(legacy), "upgraded": len(legacy) if apply else 0}


def upgrade_sessions(url: Optional[str] = None, *, apply: bool = False) -> dict:
    with transaction(url) as conn:
        if conn.execute(text("SELECT to_regclass('app_sessions')")).scalar() is None:
            return {"sessions": 0, "plain": 0, "upgraded": 0}
        rows = conn.execute(text("SELECT id, token FROM app_sessions ORDER BY id FOR UPDATE")).all()
        # A digest starts "s256:"; an issued token never contains a colon.
        plain = [row for row in rows if not row.token.startswith("s256:")]
        if apply:
            for row in plain:
                conn.execute(
                    text("UPDATE app_sessions SET token = :t WHERE id = :i"),
                    {"t": session_digest(row.token), "i": row.id},
                )
    return {"sessions": len(rows), "plain": len(plain), "upgraded": len(plain) if apply else 0}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the changes")
    args = parser.parse_args(argv)
    load_dotenv()
    url = database_url()
    print(f"database: {url.rsplit('/', 1)[-1]}")
    report = upgrade(url, apply=args.apply)
    print("passwords:", report)
    sessions = upgrade_sessions(url, apply=args.apply)
    print("sessions: ", sessions)
    if (report["legacy"] or sessions["plain"]) and not args.apply:
        print("Nothing was changed. Back up the database, then run again with --apply.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
