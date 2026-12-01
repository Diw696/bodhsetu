"""Admin view of the Supervisor's audit trail.

Only accounts listed in ``NIYAMSETU_ADMIN_CONTACTS`` may read it; everyone
else gets a 404, so the endpoint's existence is not advertised. Rows hold
hashed account references, step metadata and counts -- no question text,
profile values, tokens or keys (see ``audit.py``).
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, Query, Request, status

from backend.app.api.dependencies import Repository, get_repository
from backend.app.api.errors import ApiError
from backend.app.api.visibility import viewer_contact
from backend.app.supervisor.audit import is_admin, list_events, list_runs

__all__ = ["admin_router"]

admin_router = APIRouter(prefix="/admin", tags=["admin"])


def _require_admin(request: Request) -> None:
    if not is_admin(viewer_contact(request)):
        raise ApiError("NOT_FOUND", "Not found.", status.HTTP_404_NOT_FOUND)


@admin_router.get("/supervisor", summary="Recent Supervisor runs and application events (admins only)")
def supervisor_log(request: Request, limit: int = Query(50, ge=1, le=500),
                   repository: Repository = Depends(get_repository)) -> Dict[str, Any]:
    _require_admin(request)
    url = getattr(repository, "url", None)
    runs = list_runs(url, limit)
    events = list_events(url, limit * 2)
    summary: Dict[str, Any] = {"runs": len(runs)}
    if runs:
        summary["failed"] = sum(r["status"] == "failed" for r in runs)
        summary["degraded"] = sum(r["status"] == "degraded" for r in runs)
        summary["llm_calls"] = sum(r["llm_calls"] or 0 for r in runs)
        summary["tokens"] = sum((r["prompt_tokens"] or 0) + (r["completion_tokens"] or 0) for r in runs)
        durations = sorted(r["duration_ms"] or 0 for r in runs)
        summary["p50_ms"] = durations[len(durations) // 2]
        summary["p90_ms"] = durations[min(len(durations) - 1, int(len(durations) * 0.9))]
    return {"summary": summary, "runs": runs, "events": events}


@admin_router.get("/whoami", summary="Whether the signed-in account is an admin")
def whoami(request: Request) -> Dict[str, Any]:
    return {"admin": is_admin(viewer_contact(request))}
