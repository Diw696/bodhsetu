"""Recording Supervisor runs and application events.

Privacy rules, enforced here rather than trusted to callers:

* the account is stored as ``account_ref`` -- a salted one-way hash, enough to
  group one account's runs for debugging, useless for finding who it is;
* a step keeps its name, agent, status, timing, tool and model -- never its
  free-text detail, which can quote the question or a profile value;
* event ``detail`` is filtered to a small allowlist of keys.

Recording never raises: an audit failure must not fail the user's request.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from typing import Any, Dict, Iterable, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

logger = logging.getLogger("niyamsetu.supervisor")

__all__ = ["SCHEMA_VERSION", "StepRecord", "RunRecord", "account_ref", "new_request_id", "record_run",
           "record_event", "list_runs", "list_events", "is_admin", "EVENT_KINDS"]

SCHEMA_VERSION = "supervisor/1"

EVENT_KINDS = frozenset({
    "document_uploaded", "document_discovered", "document_verified", "document_rejected",
    "document_ingested", "question_asked", "comparison_started", "impact_requested",
    "profile_updated", "citation_check_failed",
})

#: The only detail keys an event may carry: ids, counts, statuses, hosts.
_EVENT_KEYS = frozenset({"document_id", "version_id", "base_version_id", "compare_version_id", "host",
                         "status", "count", "reason", "intents", "found_via", "checksum", "pages",
                         "rejected", "failed"})


class StepRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    agent: str = ""
    status: str
    ms: float = 0.0
    tool: Optional[str] = None
    model: Optional[str] = None
    llm_calls: int = 0
    input_schema: Optional[str] = None
    output_schema: Optional[str] = None


class RunRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str
    account_ref: Optional[str] = None
    operation: Literal["ask", "impact", "discovery"]
    intents: List[str] = Field(default_factory=list)
    steps: List[StepRecord] = Field(default_factory=list)
    models: List[str] = Field(default_factory=list)
    status: Literal["ok", "degraded", "failed"] = "ok"
    verification: Dict[str, Any] = Field(default_factory=dict)
    failure: Optional[str] = None
    duration_ms: float = 0.0
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    schema_version: str = SCHEMA_VERSION


def account_ref(contact: Optional[str]) -> Optional[str]:
    """A stable, non-reversible reference for an account (None when anonymous)."""
    contact = (contact or "").strip().lower()
    if not contact:
        return None
    salt = os.environ.get("NIYAMSETU_AUDIT_SALT", "bodhsetu-audit")
    return "acct_" + hashlib.sha256(f"{salt}:{contact}".encode("utf-8")).hexdigest()[:16]


def new_request_id() -> str:
    return "req_" + uuid.uuid4().hex[:20]


def _ready(conn, table: str) -> bool:
    return conn.execute(text("SELECT to_regclass(:t)"), {"t": f"public.{table}"}).scalar() is not None


def record_run(run: RunRecord, url: Optional[str]) -> bool:
    try:
        from backend.app.db.engine import transaction

        with transaction(url) as conn:
            if not _ready(conn, "supervisor_runs"):
                return False
            conn.execute(text(
                "INSERT INTO supervisor_runs (request_id, account_ref, operation, intents, steps, models, status, "
                "verification, failure, duration_ms, llm_calls, prompt_tokens, completion_tokens, schema_version) "
                "VALUES (:rid, :acct, :op, CAST(:intents AS JSONB), CAST(:steps AS JSONB), CAST(:models AS JSONB), "
                ":status, CAST(:ver AS JSONB), :failure, :ms, :calls, :pt, :ct, :sv) "
                "ON CONFLICT (request_id) DO NOTHING"),
                {"rid": run.request_id, "acct": run.account_ref, "op": run.operation,
                 "intents": json.dumps(run.intents), "steps": json.dumps([s.model_dump() for s in run.steps]),
                 "models": json.dumps(sorted(set(run.models))), "status": run.status,
                 "ver": json.dumps(run.verification, default=str), "failure": (run.failure or None),
                 "ms": run.duration_ms, "calls": run.llm_calls, "pt": run.prompt_tokens,
                 "ct": run.completion_tokens, "sv": run.schema_version})
        return True
    except Exception as exc:  # noqa: BLE001 - auditing must never fail a request
        logger.warning("supervisor run not recorded (%s)", type(exc).__name__)
        return False


def record_event(kind: str, contact: Optional[str], url: Optional[str], *, request_id: Optional[str] = None,
                 **detail: Any) -> bool:
    if kind not in EVENT_KINDS:
        raise ValueError(f"unknown event kind {kind!r}")
    safe = {k: v for k, v in detail.items() if k in _EVENT_KEYS and v is not None}
    try:
        from backend.app.db.engine import transaction

        with transaction(url) as conn:
            if not _ready(conn, "app_events"):
                return False
            conn.execute(text("INSERT INTO app_events (kind, account_ref, request_id, detail) "
                              "VALUES (:k, :a, :r, CAST(:d AS JSONB))"),
                         {"k": kind, "a": account_ref(contact), "r": request_id,
                          "d": json.dumps(safe, default=str)})
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("event %s not recorded (%s)", kind, type(exc).__name__)
        return False


def _rows(url: Optional[str], sql: str, limit: int) -> List[Dict[str, Any]]:
    from backend.app.db.engine import connection

    with connection(url) as conn:
        table = "supervisor_runs" if "supervisor_runs" in sql else "app_events"
        if not _ready(conn, table):
            return []
        return [dict(r._mapping) for r in conn.execute(text(sql), {"n": limit}).all()]


def list_runs(url: Optional[str], limit: int = 50) -> List[Dict[str, Any]]:
    return _rows(url, "SELECT request_id, account_ref, operation, intents, steps, models, status, verification, "
                      "failure, duration_ms, llm_calls, prompt_tokens, completion_tokens, schema_version, created_at "
                      "FROM supervisor_runs ORDER BY created_at DESC LIMIT :n", limit)


def list_events(url: Optional[str], limit: int = 100) -> List[Dict[str, Any]]:
    return _rows(url, "SELECT kind, account_ref, request_id, detail, created_at FROM app_events "
                      "ORDER BY created_at DESC LIMIT :n", limit)


def is_admin(contact: Optional[str]) -> bool:
    """Admins are the accounts named in NIYAMSETU_ADMIN_CONTACTS (comma-separated)."""
    contact = (contact or "").strip().lower()
    if not contact:
        return False
    try:
        from backend.app.db.config import load_dotenv

        load_dotenv()
    except Exception:  # noqa: BLE001
        pass
    allowed = {c.strip().lower() for c in os.environ.get("NIYAMSETU_ADMIN_CONTACTS", "").split(",") if c.strip()}
    return contact in allowed


def steps_from_agent_trace(trace: Iterable[Dict[str, Any]]) -> List[StepRecord]:
    """The Ask Supervisor's trace, without its free-text detail."""
    out = []
    for e in trace or []:
        out.append(StepRecord(name=str(e.get("step") or ""), agent=str(e.get("agent") or ""),
                              status=str(e.get("status") or ""), ms=float(e.get("ms") or 0.0),
                              tool=e.get("tool")))
    return out
