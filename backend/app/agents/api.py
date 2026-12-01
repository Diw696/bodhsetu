"""The agent router: ``POST /api/agent/ask`` and ``GET /api/agent/tools``.

``/agent/ask`` streams newline-delimited JSON: one ``step`` event each time an
agent starts or finishes real work (the event is emitted from inside that
work, so the progress the user sees is the execution, not an animation), one
``plan`` event, and a final ``result`` carrying an ``AskResponse``-compatible
payload plus an ``agent`` block (intents, plan, trace, verification, metrics).
``?stream=false`` returns only the final payload, for tests and evaluation.

``/api/ask`` is unchanged and still answers everything it answered before;
this route reuses it for every written answer.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import queue
import threading
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from backend.app.agents.orchestrator import Supervisor
from backend.app.agents.schemas import AgentAskRequest
from backend.app.agents.tools import ToolContext, tool_catalog
from backend.app.api.auth import get_ask_profile
from backend.app.api.dependencies import Repository, get_repository
from backend.app.api.errors import ApiError
from backend.app.api.visibility import viewer_contact
from backend.app.ask.api import ask as ask_route
from backend.app.ask.api import get_ask_service_dependency
from backend.app.ask.schemas import AskRequest
from backend.app.ask.service import AskService

logger = logging.getLogger("niyamsetu.agents.api")

__all__ = ["agent_router", "get_router_provider"]

agent_router = APIRouter(prefix="/agent", tags=["agent"])

_ROUTER_LOCK = threading.Lock()
_ROUTER: Dict[str, Any] = {}


def get_router_provider() -> Optional[Any]:
    """The model used only for ambiguous routing, or None.

    The same provider and key as Ask, with a smaller model by default
    (``NIYAMSETU_AGENT_ROUTER_MODEL``, default ``openai/gpt-oss-20b`` on Groq):
    on Groq each model has its own rate limit, so routing never eats the
    answer model's tokens-per-minute budget.
    """
    with _ROUTER_LOCK:
        if "provider" in _ROUTER:
            return _ROUTER["provider"]
        provider = None
        try:
            from backend.app.db.config import load_dotenv
            from rag_module.config.settings import get_settings
            from rag_module.generation.providers import resolve_provider

            load_dotenv()
            settings = get_settings()
            default = "openai/gpt-oss-20b" if str(settings.llm_provider).lower() == "groq" else settings.llm_model_name
            model = os.environ.get("NIYAMSETU_AGENT_ROUTER_MODEL", "").strip() or default
            provider = resolve_provider(dataclasses.replace(settings, llm_model_name=model))
        except Exception as exc:  # noqa: BLE001 - routing falls back to rules
            logger.warning("router model unavailable (%s)", type(exc).__name__)
        _ROUTER["provider"] = provider
        return provider


def _impact_provider() -> Optional[Any]:
    """The answer model, for the impact explainer only (its drafts are checked)."""
    try:
        from backend.app.watch.service import _model_provider

        return _model_provider()
    except Exception:  # noqa: BLE001
        return None


def build_context(http_request: Request, body: AgentAskRequest, service: AskService) -> ToolContext:
    from backend.app.comparison.api import get_comparison_service
    from backend.app.persona.repository import FactStore
    from backend.app.watch.repository import WatchStore

    url = getattr(service.repository, "url", None)
    contact = viewer_contact(http_request)
    ctx = ToolContext(
        contact=contact,
        profile=get_ask_profile(http_request) if body.personalize else {},
        url=url,
        ask_service=service,
        comparison_service=get_comparison_service(),
        fact_store=FactStore(url),
        watch_store=WatchStore(url),
        impact_provider=_impact_provider(),
    )
    _ = ctx.hidden  # resolved once, before any agent runs in a thread
    return ctx


def audit_agent_run(ctx: ToolContext, result: Dict[str, Any]) -> None:
    """Hand the finished Ask run to the Supervisor audit trail (no question text, no profile)."""
    from backend.app.supervisor.audit import (RunRecord, account_ref, new_request_id, record_event, record_run,
                                              steps_from_agent_trace)

    agent = result.get("agent") or {}
    metrics = agent.get("metrics") or {}
    verification = agent.get("verification") or {}
    failed = [s for s in agent.get("trace") or [] if s.get("status") == "failed"]
    model = result.get("generation_model")
    run = RunRecord(
        request_id=new_request_id(), account_ref=account_ref(ctx.contact), operation="ask",
        intents=list(agent.get("intents") or []), steps=steps_from_agent_trace(agent.get("trace")),
        models=[m for m in (model, metrics.get("router_model")) if m],
        status="degraded" if failed or metrics.get("tool_errors") else "ok",
        verification={k: verification.get(k) for k in ("status", "checked", "valid") if k in verification}
        | {"generation_mode": result.get("generation_mode")},
        failure=", ".join(sorted({str(e) for e in metrics.get("tool_errors") or []})) or None,
        duration_ms=float(metrics.get("total_ms") or result.get("took_ms") or 0),
        llm_calls=int(metrics.get("llm_calls") or 0), prompt_tokens=int(metrics.get("prompt_tokens") or 0),
        completion_tokens=int(metrics.get("completion_tokens") or 0))
    record_run(run, ctx.url)
    record_event("question_asked", ctx.contact, ctx.url, request_id=run.request_id, intents=run.intents)
    if verification and verification.get("status") in ("unverified", "partially_verified")             and (verification.get("checked") or 0) > (verification.get("valid") or 0):
        record_event("citation_check_failed", ctx.contact, ctx.url, request_id=run.request_id,
                     count=(verification.get("checked") or 0) - (verification.get("valid") or 0))


@agent_router.post("/ask", summary="Ask anything: intents are detected and the needed agents run")
def agent_ask(
    http_request: Request,
    body: AgentAskRequest,
    stream: bool = Query(True, description="Stream progress events as NDJSON."),
    service: AskService = Depends(get_ask_service_dependency),
    _repository: Repository = Depends(get_repository),
):
    ctx = build_context(http_request, body, service)

    def answer(request: Dict[str, Any]) -> Dict[str, Any]:
        return ask_route(http_request, AskRequest(**request), service).model_dump()

    router = get_router_provider()
    if not stream:
        result = Supervisor(ctx, answer=answer, router=router).run(body)
        audit_agent_run(ctx, result)
        return JSONResponse(result)

    events: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()

    def work() -> None:
        try:
            result = Supervisor(ctx, answer=answer, router=router, emit=events.put).run(body)
            events.put({"type": "result", "response": result})
            audit_agent_run(ctx, result)
        except ApiError as exc:
            events.put({"type": "error", "code": exc.code, "message": exc.message})
        except Exception:  # noqa: BLE001 - never a traceback to the browser
            logger.exception("agent run failed")
            events.put({"type": "error", "code": "INTERNAL_ERROR",
                        "message": "The assistant hit an internal error. The detail is in the server log."})
        finally:
            events.put(None)

    threading.Thread(target=work, name="agent-run", daemon=True).start()

    def lines():
        while True:
            item = events.get()
            if item is None:
                return
            yield json.dumps(item, default=str, ensure_ascii=False) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@agent_router.get("/tools", summary="The tool registry: names, descriptions and input schemas")
def agent_tools() -> Dict[str, Any]:
    return {"framework": "native", "tools": tool_catalog()}
