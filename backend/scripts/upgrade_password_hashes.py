"""Wrap every old unsalted password hash in salted scrypt. Back up first.

    python -m backend.scripts.upgrade_password_hashes            # report only
    python -m backend.scripts.upgrade_password_hashes --apply

No password changes and no account is locked out: each user signs in with the
same password as before, and their hash is then stored in the current format.
Safe to run twice. All rows are updated in one transaction. No hash is printed.
"""

from __future__ import annotations

import argparse
from typing import Optional, Sequence

from sqlalchemy import text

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


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the changes")
    args = parser.parse_args(argv)
    load_dotenv()
    url = database_url()
    print(f"database: {url.rsplit('/', 1)[-1]}")
    report = upgrade(url, apply=args.apply)
    print(report)
    if report["legacy"] and not args.apply:
        print("Nothing was changed. Back up the database, then run again with --apply.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
