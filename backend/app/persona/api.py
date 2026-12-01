"""``/api/me/facts`` and ``/api/me/eligibility``. Signed-in accounts only.

The account is always taken from the session token, never from the request, so
one account cannot read or write another's facts.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.auth import get_ask_profile
from backend.app.api.dependencies import Repository, get_repository
from backend.app.api.errors import ApiError
from backend.app.api.visibility import viewer_contact
from backend.app.persona.facts import FACTS, describe_fact, normalise_value
from backend.app.persona.repository import FactStore
from backend.app.persona.rules import evaluate_all, known_values
from rag_module.personalization import occupation_key

logger = logging.getLogger("niyamsetu.persona")

__all__ = ["persona_router", "get_fact_store", "require_contact"]

persona_router = APIRouter(prefix="/me", tags=["persona"])


def require_contact(request: Request) -> str:
    contact = viewer_contact(request)
    if not contact:
        raise ApiError("AUTH_REQUIRED", "Sign in to use your profile memory.",
                       status.HTTP_401_UNAUTHORIZED)
    return contact


def get_fact_store(repository: Repository = Depends(get_repository)) -> FactStore:
    return FactStore(getattr(repository, "url", None))


def _storage_failed(exc: Exception) -> ApiError:
    logger.warning("profile memory unavailable (%s)", type(exc).__name__)
    return ApiError("INTERNAL_ERROR",
                    "Profile memory is unavailable. Has the database migration been run?",
                    status.HTTP_503_SERVICE_UNAVAILABLE)


def _invalidate_impacts(store: FactStore, contact: str) -> None:
    """A changed fact makes this account's impact verdicts stale: drop them.

    They are recomputed the next time they are viewed. (Their inputs hash
    would catch the change anyway; this makes it immediate and explicit.)
    """
    try:
        from backend.app.impact.repository import ImpactStore

        ImpactStore(getattr(store, "_url", None)).invalidate_user(contact)
    except Exception as exc:  # noqa: BLE001 - never block saving a fact
        logger.warning("impact invalidation skipped (%s)", type(exc).__name__)


def _payload(store: FactStore, contact: str) -> Dict[str, Any]:
    rows = store.list(contact)

    def shape(row: Dict[str, Any]) -> Dict[str, Any]:
        spec = FACTS.get(row["fact_key"])
        return {"key": row["fact_key"], "value": row["value"],
                "label": spec.label if spec else row["fact_key"],
                "display": describe_fact(row["fact_key"], row["value"]),
                "source": row["source"], "said": row["said"],
                "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None}

    return {
        "facts": [shape(r) for r in rows if r["status"] == "confirmed"],
        "proposed": [shape(r) for r in rows if r["status"] == "proposed"],
        "available": [{"key": s.key, "label": s.label, "kind": s.kind,
                       "question": s.question, "choices": list(s.choices)} for s in FACTS.values()],
    }


class FactIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(..., max_length=60)
    value: str = Field(..., max_length=60)


@persona_router.get("/facts", summary="What the assistant remembers about you")
def list_facts(request: Request, store: FactStore = Depends(get_fact_store)) -> Dict[str, Any]:
    contact = require_contact(request)
    try:
        return _payload(store, contact)
    except Exception as exc:  # noqa: BLE001
        raise _storage_failed(exc) from exc


@persona_router.post("/facts", summary="Save or confirm one fact")
def save_fact(body: FactIn, request: Request, store: FactStore = Depends(get_fact_store)) -> Dict[str, Any]:
    contact = require_contact(request)
    value = normalise_value(body.key, body.value)
    if value is None:
        raise ApiError("VALIDATION_ERROR", "That is not a valid value for this fact.",
                       status.HTTP_422_UNPROCESSABLE_CONTENT, {"key": body.key})
    try:
        pending = {r["fact_key"]: r for r in store.list(contact) if r["status"] == "proposed"}
        offered = pending.get(body.key)
        # Confirming what chat proposed keeps the user's own words with it.
        from_chat = bool(offered and offered["value"] == value)
        store.confirm(contact, body.key, value,
                      source="chat" if from_chat else "manual",
                      said=offered["said"] if from_chat else None)
        _invalidate_impacts(store, contact)
        from backend.app.supervisor.audit import record_event

        record_event("profile_updated", contact, store._url, reason=body.key)  # the key, never the value
        return _payload(store, contact)
    except Exception as exc:  # noqa: BLE001
        raise _storage_failed(exc) from exc


@persona_router.delete("/facts/{key}", summary="Forget one fact, or dismiss a proposal")
def delete_fact(key: str, request: Request, proposed_only: bool = False,
                store: FactStore = Depends(get_fact_store)) -> Dict[str, Any]:
    contact = require_contact(request)
    try:
        store.delete(contact, key, "proposed" if proposed_only else None)
        _invalidate_impacts(store, contact)
        return _payload(store, contact)
    except Exception as exc:  # noqa: BLE001
        raise _storage_failed(exc) from exc


@persona_router.delete("/facts", summary="Forget everything")
def delete_all_facts(request: Request, store: FactStore = Depends(get_fact_store)) -> Dict[str, Any]:
    contact = require_contact(request)
    try:
        store.delete_all(contact)
        _invalidate_impacts(store, contact)
        return _payload(store, contact)
    except Exception as exc:  # noqa: BLE001
        raise _storage_failed(exc) from exc


@persona_router.get("/eligibility", summary="Rule-based eligibility from your confirmed facts")
def eligibility(request: Request, store: FactStore = Depends(get_fact_store)) -> Dict[str, Any]:
    """Decided by rules, each quoted from the scheme document. No model call."""
    contact = require_contact(request)
    profile = get_ask_profile(request)
    try:
        confirmed = store.confirmed(contact)
    except Exception as exc:  # noqa: BLE001
        raise _storage_failed(exc) from exc
    occupation = occupation_key(profile) if profile else None
    return {"decided_by": "rules", "schemes": evaluate_all(known_values(confirmed, profile), occupation)}
