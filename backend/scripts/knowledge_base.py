"""Prepare a clean knowledge base for testing freshly uploaded PDFs.

Three commands. Only ``reset`` deletes anything, and only with ``--confirm``.

  inventory  What a database holds: documents, versions, segments, owners,
             official imports, Watch rows, accounts, and the file artefacts.

  create     Make a NEW, empty database (default ``niyamsetu_hackathon``) with
             every migration and the auth tables. Nothing existing is touched.
             ``--copy-accounts-from DB`` copies sign-in accounts (not sessions,
             facts or documents) so people can sign in with their usual
             password; it is off unless asked for.

  reset      Remove every document from ONE database and everything that
             depends on it (pages, segments, provenance, ingestion jobs,
             ownership links, Watch follows/runs/alerts). Dry run by default:
             it prints exactly what would go. With ``--confirm <dbname>`` it
             first writes a pg_dump to ``backups/``, deletes inside a single
             transaction, moves the document artefacts and the embedding cache
             into the same backup folder (moved, not deleted), and verifies:
             zero documents left, accounts, sessions and saved facts
             byte-identical, migrations unchanged.

             Never removed: app_users, app_sessions, user_facts,
             schema_migrations, the schema itself, source code, evaluation data.

Usage:
  python -m backend.scripts.knowledge_base inventory [--db NAME]
  python -m backend.scripts.knowledge_base create [--name niyamsetu_hackathon] [--copy-accounts-from niyamsetu_app]
  python -m backend.scripts.knowledge_base reset --db NAME [--confirm NAME]
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.app.db.config import REPO_ROOT, database_url, load_dotenv

PG_BIN = Path(os.environ.get("NIYAMSETU_PG_BIN", r"C:\Program Files\PostgreSQL\18\bin"))

#: Deleted by ``reset``, children first. Each is (table, WHERE over documents).
DEPENDENTS = (
    ("impact_assessments", None),
    ("change_impacts", None),
    ("watch_alerts", "document_public_id IN (SELECT public_id FROM documents)"),
    ("watch_runs", "document_public_id IN (SELECT public_id FROM documents)"),
    ("watch_follows", "document_public_id IN (SELECT public_id FROM documents)"),
    ("user_documents", "document_public_id IN (SELECT public_id FROM documents)"),
    ("segment_pages", None),
    ("segments", None),
    ("page_removed_lines", None),
    ("pages", None),
    ("ingestion_jobs", None),
    ("document_versions", None),
    ("documents", None),
)
PRESERVED = ("app_users", "app_sessions", "user_facts", "schema_migrations")
#: Removed as well with --include-accounts: every account, session and saved
#: fact, and every Watch row. schema_migrations is never touched.
ACCOUNT_TABLES = ("watch_alerts", "watch_runs", "watch_follows", "user_documents",
                  "user_facts", "app_sessions", "app_users")


def _url_for(db: Optional[str]) -> str:
    load_dotenv()
    url = make_url(database_url())
    return url.set(database=db).render_as_string(hide_password=False) if db else url.render_as_string(hide_password=False)


def _artefact_dirs(db: Optional[str]) -> List[str]:
    """The upload folders belonging to ONE database, relative to the repo.

    The database named in ``.env`` uses the folders named in ``.env``; any
    other database uses ``data/<db>/processed`` and ``data/<db>/raw`` (what
    ``verify_fresh_kb`` and a server started for it use). A reset never
    touches another database's files.
    """
    load_dotenv()
    if not db or db == os.environ.get("NIYAMSETU_DB_NAME"):
        return [os.environ.get("NIYAMSETU_PROCESSED_DIR", ""), os.environ.get("NIYAMSETU_RAW_DIR", "")]
    return [f"data/{db}/processed", f"data/{db}/raw"]


def _tables(conn) -> List[str]:
    # Base tables only: segment_citations is a view over segments and goes with them.
    return list(conn.execute(text(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema='public' AND table_type='BASE TABLE'")).scalars())


def _count(conn, table: str, where: Optional[str] = None) -> int:
    return int(conn.execute(text(f"SELECT count(*) FROM {table}" + (f" WHERE {where}" if where else ""))).scalar())


def _digest(conn, table: str) -> str:
    if table not in _tables(conn):
        return "absent"
    rows = conn.execute(text(f"SELECT * FROM {table} ORDER BY 1")).all()
    return f"{len(rows)}:{hashlib.sha256(repr(rows).encode()).hexdigest()[:16]}"


def inventory(db: Optional[str]) -> Dict[str, object]:
    url = _url_for(db)
    engine = create_engine(url)
    report: Dict[str, object] = {"database": make_url(url).database}
    with engine.connect() as conn:
        present = set(_tables(conn))
        for table, _ in DEPENDENTS:
            if table in present:
                report[table] = _count(conn, table)
        for table in PRESERVED:
            if table in present:
                report[f"keep:{table}"] = _count(conn, table)
        if "documents" in present:
            report["official_imports"] = _count(conn, "documents", "document_group LIKE 'official-%'") \
                if "document_group" in {c for c in conn.execute(text(
                    "SELECT column_name FROM information_schema.columns WHERE table_name='documents'")).scalars()} \
                else "n/a"
            report["documents_without_owner"] = _count(
                conn, "documents d",
                "NOT EXISTS (SELECT 1 FROM user_documents u WHERE u.document_public_id=d.public_id)"
            ) if "user_documents" in present else "n/a"
    engine.dispose()
    for rel in _artefact_dirs(db):
        path = REPO_ROOT / rel
        report[f"files:{rel}"] = sum(1 for _ in path.rglob("*") if _.is_file()) if rel and path.exists() else 0
    cache = REPO_ROOT / "data" / "app" / "embedding_cache.sqlite"
    report["embedding_cache_bytes"] = cache.stat().st_size if cache.exists() else 0
    return report


def create(name: str, copy_accounts_from: Optional[str]) -> None:
    from backend.app.api.auth import SESSION_TABLE_DDL, TABLE_DDL, USER_DOCUMENT_TABLE_DDL
    from backend.app.db.migrate import migrate

    if not name.replace("_", "").isalnum():
        raise SystemExit("database name must be letters, digits and underscores")
    admin = create_engine(_url_for("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        if conn.execute(text("SELECT 1 FROM pg_database WHERE datname=:n"), {"n": name}).scalar():
            raise SystemExit(f"{name} already exists; nothing was changed.")
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    admin.dispose()
    url = _url_for(name)
    applied = migrate(url)
    engine = create_engine(url)
    with engine.begin() as conn:
        for ddl in (TABLE_DDL, SESSION_TABLE_DDL, USER_DOCUMENT_TABLE_DDL):
            conn.execute(text(ddl))
    print(f"created {name}; migrations applied: {', '.join(applied)}")
    if copy_accounts_from:
        source = create_engine(_url_for(copy_accounts_from))
        with source.connect() as s:
            rows = [dict(r) for r in s.execute(text("SELECT * FROM app_users ORDER BY id")).mappings()]
        with engine.begin() as conn:
            for row in rows:
                row.pop("id", None)
                cols = ", ".join(row)
                conn.execute(text(f"INSERT INTO app_users ({cols}) VALUES ({', '.join(':' + c for c in row)})"), row)
        print(f"copied {len(rows)} accounts (no sessions, facts or documents)")
        source.dispose()
    engine.dispose()


def reset(db: str, confirm: Optional[str], clear_embedding_cache: bool = False,
          include_accounts: bool = False) -> int:
    before = inventory(db)
    keep = ("schema_migrations",) if include_accounts else PRESERVED
    print("Would remove:" if confirm != db else "Removing:")
    for table, _ in DEPENDENTS:
        if table in before:
            print(f"  {table:20} {before[table]}")
    print("Upload folders:", ", ".join(_artefact_dirs(db)))
    if include_accounts:
        print("ALSO removing every account, session and saved fact:",
              ", ".join(f"{k[5:]}={v}" for k, v in before.items() if k.startswith("keep:") and k[5:] in ACCOUNT_TABLES))
    print("Kept unchanged:", ", ".join(f"{k[5:]}={v}" for k, v in before.items()
                                      if k.startswith("keep:") and k[5:] in keep))
    if confirm != db:
        print(f"\nDry run. Nothing changed. To proceed: reset --db {db} --confirm {db}")
        return 0

    url = _url_for(db)
    parsed = make_url(url)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = REPO_ROOT / "backups" / f"reset_{db}_{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=False)
    dump = backup_dir / f"{db}.dump"
    subprocess.run([str(PG_BIN / "pg_dump.exe"), "-h", parsed.host or "localhost", "-p", str(parsed.port or 5432),
                    "-U", parsed.username, "-Fc", "-f", str(dump), db],
                   check=True, env={**os.environ, "PGPASSWORD": parsed.password or ""})
    print(f"backup written: {dump.relative_to(REPO_ROOT)} ({dump.stat().st_size} bytes)")

    engine = create_engine(url)
    with engine.connect() as conn:
        kept = {t: _digest(conn, t) for t in keep}
    with engine.begin() as conn:
        present = set(_tables(conn))
        conn.execute(text("UPDATE document_versions SET supersedes_version_id = NULL"))
        for table, where in DEPENDENTS:
            if table in present:
                conn.execute(text(f"DELETE FROM {table}" + (f" WHERE {where}" if where else "")))
        if include_accounts:
            for table in ACCOUNT_TABLES:
                if table in present:
                    conn.execute(text(f"DELETE FROM {table}"))
    with engine.connect() as conn:
        after_kept = {t: _digest(conn, t) for t in keep}
        wiped = [t for t, _ in DEPENDENTS] + (list(ACCOUNT_TABLES) if include_accounts else [])
        left = {t: _count(conn, t) for t in dict.fromkeys(wiped) if t in set(_tables(conn))}
    engine.dispose()

    moved = []
    for rel in _artefact_dirs(db):
        path = REPO_ROOT / rel
        if rel and path.exists() and path.resolve().is_relative_to((REPO_ROOT / "data").resolve()):
            shutil.move(str(path), str(backup_dir / rel.replace("/", "_")))
            path.mkdir(parents=True, exist_ok=True)
            moved.append(rel)
    cache = REPO_ROOT / "data" / "app" / "embedding_cache.sqlite"
    if clear_embedding_cache and cache.exists():
        shutil.move(str(cache), str(backup_dir / cache.name))
        moved.append(str(cache.relative_to(REPO_ROOT)))

    ok = all(v == 0 for v in left.values()) and kept == after_kept
    print("rows left:", left)
    print(", ".join(keep), "unchanged:", kept == after_kept)
    print("moved into the backup folder:", moved or "nothing")
    print("RESET VERIFIED" if ok else "RESET CHECK FAILED -- restore with pg_restore from the dump above")
    print("Restart the server so Ask rebuilds its index from the now-empty corpus.")
    return 0 if ok else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("inventory")
    p.add_argument("--db")
    p = sub.add_parser("create")
    p.add_argument("--name", default="niyamsetu_hackathon")
    p.add_argument("--copy-accounts-from")
    p = sub.add_parser("reset")
    p.add_argument("--db", required=True)
    p.add_argument("--confirm")
    p.add_argument("--include-accounts", action="store_true",
                   help="Also delete every account, session, saved fact and Watch row.")
    p.add_argument("--clear-embedding-cache", action="store_true",
                   help="Also move the shared embedding cache aside (it is keyed by text, so stale entries are harmless).")
    args = parser.parse_args(argv)
    if args.command == "inventory":
        for key, value in inventory(args.db).items():
            print(f"{key:40} {value}")
        return 0
    if args.command == "create":
        create(args.name, args.copy_accounts_from)
        return 0
    return reset(args.db, args.confirm, args.clear_embedding_cache, args.include_accounts)


if __name__ == "__main__":
    sys.exit(main())
