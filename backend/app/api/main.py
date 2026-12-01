"""The FastAPI application factory.

Run it:

    .venv\\Scripts\\python -m uvicorn backend.app.api.main:app --reload

Swagger UI is at ``/docs``, ReDoc at ``/redoc``, and the OpenAPI document at
``/openapi.json``.

A factory (``create_app``) rather than a module-level app built by side
effect: the tests need to build an application with overridden dependencies
and no database, and that is only possible if construction is a function call.
The module-level ``app`` exists for uvicorn and simply calls the factory.
"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app.api.dependencies import Settings, get_repository, get_settings
from backend.app.api.auth import auth_router
from backend.app.api.errors import install_exception_handlers
from backend.app.api.frontend import mount_frontend
from backend.app.api.routes import documents_router, health_router
from backend.app.ask.api import ask_router
from backend.app.ask.service import get_ask_service
from backend.app.comparison.api import compare_router
from backend.app.library_search.api import library_router, search_router
from backend.app.persona.api import persona_router
from backend.app.watch.api import watch_router
from backend.app.agents.api import agent_router
from backend.app.impact.api import impact_router
from backend.app.discovery.api import discover_router
from backend.app.supervisor.api import admin_router
from backend.app.watch.service import start_scheduler

__all__ = ["create_app", "app", "API_PREFIX"]

#: Everything lives under /api. CLAUDE.md §12 fixes this prefix, and the four
#: consumers code against it.
API_PREFIX = "/api"

DESCRIPTION = """
Backend for **NiyamSetu**, an NLP-powered government policy intelligence system.

Ingests official policy PDFs and exposes them as documents, versions, pages and
clauses — with **page-level provenance preserved end to end**.

### What makes this API unusual

Every clause carries the pages it came from and the character range on each.
A clause spanning two pages returns **both**, never collapsed onto one. The
`offset_basis` field on every response names which page text those character
ranges index into (`normalized_text`) — slice a different field and the span
will be wrong.

### Library & Search

`/api/search`, `/api/search/clauses`, `/api/search/suggest` and
`/api/library/facets` are PostgreSQL full-text search over
`segments.text_search` -- a stored `tsvector` with a GIN index. Clause hits
carry the same page provenance as `/clauses`, so every search result is
citable. `strategy=ilike` runs a substring match instead, as the measured
comparison baseline; `semantic` and `hybrid` are planned, not implemented.

### Compare

`/api/compare/options` lists the version pairs the stored corpus can actually
support, and `POST /api/compare` aligns two versions' clauses and classifies
every one as added, removed, modified or unchanged. **Renumbering and
reordering are not modifications**, nothing is forced into a match, and each
side of each change carries a *verified* citation: the stored character
offsets are sliced out of the stored page text and checked, and
`evidence.status` says whether that worked. `/api/compare/entities` is the
rule-based entity-extraction baseline, kept on its own endpoint so nothing in
alignment depends on it.

### Ask

`POST /api/ask` answers a natural-language question from the stored clauses.
Retrieval is **hybrid**: BM25 and dense embeddings are fused by Reciprocal
Rank Fusion, so a question can match on wording or on meaning. Every citation
in an answer was **checked against the stored clause text** before it was
returned, and `verification_status` says which check passed; a source the
model invented is stripped and reported rather than shown.

`generation_mode` is the field to read before trusting the prose. `llm` means
a configured language model wrote it. `extractive` means no model is
configured and the answer is assembled verbatim out of the source clauses --
never presented as model-written. `GET /api/ask/status` reports which, before
the user asks anything.

### Not here yet

Classification is another module's work. This API is the contract it reads
through.
"""


def _warm_up_ask() -> None:
    """Build the Ask index now, so the first user does not wait for it."""
    try:
        get_ask_service(get_repository()).ensure_ready()
    except Exception:  # noqa: BLE001 - it is built again on the first question
        logging.getLogger("niyamsetu.api").warning(
            "ask warm-up failed; the index will be built on first use", exc_info=True
        )


@asynccontextmanager
async def _warm_up_lifespan(_: FastAPI):
    # A background thread: the server accepts requests while this runs.
    if os.environ.get("NIYAMSETU_RAG_WARMUP", "1").strip().lower() not in {"0", "false", "no", "off"}:
        threading.Thread(target=_warm_up_ask, name="ask-warm-up", daemon=True).start()
    # Policy Watch is not a citizen-facing feature for now, so the background
    # re-check is off unless NIYAMSETU_WATCH_INTERVAL_HOURS is set above 0.
    try:
        hours = float(os.environ.get("NIYAMSETU_WATCH_INTERVAL_HOURS", "0") or 0)
    except ValueError:
        hours = 0.0
    if hours > 0:
        start_scheduler(get_settings(), get_repository().url, hours)
    yield


def create_app(settings: Settings | None = None, *, warm_up: bool = False) -> FastAPI:
    """Build the application. Pass ``settings`` to override configuration."""
    resolved = settings or get_settings()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    application = FastAPI(
        lifespan=_warm_up_lifespan if warm_up else None,
        title="NiyamSetu API",
        version=resolved.api_version,
        description=DESCRIPTION,
        # Switchable so a deployment need not advertise its surface; on by
        # default for development.
        docs_url="/docs" if resolved.docs_enabled else None,
        redoc_url="/redoc" if resolved.docs_enabled else None,
        openapi_url="/openapi.json" if resolved.docs_enabled else None,
    )

    install_exception_handlers(application)
    application.include_router(health_router, prefix=API_PREFIX)
    application.include_router(documents_router, prefix=API_PREFIX)
    # Library & Search owns its routers; this is the composition point.
    application.include_router(search_router, prefix=API_PREFIX)
    application.include_router(library_router, prefix=API_PREFIX)
    # Compare owns its router too, for the same reason: everything
    # comparison-related in one directory, this file a composition point.
    application.include_router(compare_router, prefix=API_PREFIX)
    # Ask (RAG) likewise. Its index is built in the background at startup (see
    # _warm_up_lifespan) and rebuilt on a question if the corpus has changed.
    application.include_router(ask_router, prefix=API_PREFIX)
    # Auth & user profile routes
    application.include_router(auth_router, prefix=API_PREFIX)
    # Persona memory: per-account facts and rule-based eligibility.
    application.include_router(persona_router, prefix=API_PREFIX)
    # Policy Watch: the agent workflow, its trace and in-app alerts.
    application.include_router(watch_router, prefix=API_PREFIX)
    # The agent layer: intent detection, a plan, specialist agents, verification.
    application.include_router(agent_router, prefix=API_PREFIX)
    # Policy impact: what each change means for the signed-in person.
    application.include_router(impact_router, prefix=API_PREFIX)
    # Policy Discovery: search official sources, verify, add to the Library.
    application.include_router(discover_router, prefix=API_PREFIX)
    # The Supervisor's audit trail, for admins only.
    application.include_router(admin_router, prefix=API_PREFIX)

    # A browser frontend on a different port cannot read this API without
    # CORS, and the search UI is exactly that. Origins come from the
    # environment with the local dev ports as the default, so a deployment can
    # narrow it without a code change. Credentials are not allowed: the API
    # has no authentication, so there is no cookie to carry.
    if resolved.cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=list(resolved.cors_origins),
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["*"],
        )

    if settings is not None:
        # Honour an explicitly supplied Settings everywhere get_settings is
        # injected, instead of the lru_cached environment one.
        application.dependency_overrides[get_settings] = lambda: resolved

    # LAST, deliberately. A mount at "/" matches everything that has not
    # already been routed, so every API path, /docs and /openapi.json must be
    # registered before it or the static files would shadow them.
    if resolved.serve_frontend:
        mount_frontend(application)

    return application


app = create_app(warm_up=True)
