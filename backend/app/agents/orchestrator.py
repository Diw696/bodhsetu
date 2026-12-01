"""The Supervisor: plan, run the agents that are needed, verify, answer once.

Six logical agents, each a small function over typed state rather than a
separate model instance:

* **Intent**       -- rules first, a small model only when the rules are unsure.
* **Retrieval**    -- hybrid evidence through ``retrieve_policy_evidence``, or the
                      full Ask pipeline when a written answer is wanted.
* **Eligibility**  -- ``evaluate_eligibility``: curated rules or conditions parsed
                      from the document. No model decides a verdict.
* **Comparison**   -- ``compare_policy_versions``: the verified change table is the
                      answer; nothing generated can override a row.
* **Guidance**     -- documents, steps and deadlines quoted from evidence, plus the
                      grounded written answer when a model is configured.
* **Verification** -- ``verify_citations`` re-checks every citation and quote
                      against the stored clause, independently of the generator.

Why not LangGraph: the graph here is a fixed, shallow DAG (intent -> document ->
evidence -> up to three independent specialists -> verify -> compose). Plain
Python gives the same conditional routing and per-step state with no new
dependency, and every step's state is already persisted into the trace the user
sees. Checkpointing a sub-ten-second request buys nothing. See
``backend/docs/AGENT_ORCHESTRATION.md``.

Simple requests are not slowed down: a greeting, a saved fact or a single
question goes straight to the existing Ask route (zero extra model calls), and
only multi-part or document-bound requests run the full plan.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.app.agents.intent import classify_intents
from backend.app.agents.schemas import (
    AgentAskRequest,
    ComparisonResult,
    DocumentRef,
    EligibilityResult,
    EvidencePassage,
    GuidanceResult,
    IntentResult,
    PlanStep,
    TraceEvent,
    VerificationResult,
)
from backend.app.agents.tools import ToolContext, call_tool, curated_scheme_named
from backend.app.persona.facts import extract_facts

logger = logging.getLogger("niyamsetu.agents")

__all__ = ["Supervisor", "WorkflowState"]

_ELIGIBILITY_QUERY = "eligibility criteria who can apply age limit income limit conditions not eligible"
_GUIDANCE_QUERY = "documents required how to apply application procedure steps last date deadline"
_DIRECT = {"conversation", "memory", "scheme_discovery", "question"}


@dataclass
class WorkflowState:
    user_query: str
    user_id: str
    conversation_context: List[str]
    detected_intents: List[str] = field(default_factory=list)
    execution_plan: List[PlanStep] = field(default_factory=list)
    selected_tools: List[str] = field(default_factory=list)
    retrieved_evidence: Dict[str, List[EvidencePassage]] = field(default_factory=dict)
    agent_results: Dict[str, Any] = field(default_factory=dict)
    missing_information: List[str] = field(default_factory=list)
    verification_result: Optional[VerificationResult] = None
    final_response: Optional[Dict[str, Any]] = None
    document: Optional[DocumentRef] = None
    trace: List[TraceEvent] = field(default_factory=list)


class Supervisor:
    def __init__(
        self,
        ctx: ToolContext,
        *,
        answer: Callable[[Dict[str, Any]], Dict[str, Any]],
        router: Any = None,
        emit: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        #: ``answer(ask_request_dict) -> AskResponse dict`` -- the existing Ask
        #: route, reused whole: persona memory, conversation, RAG, citations.
        self.ctx = ctx
        self.answer = answer
        self.router = router
        self._emit = emit or (lambda event: None)
        self.llm_calls = 0
        self.tokens = {"prompt": 0, "completion": 0}

    # ------------------------------------------------------------- tracing

    def _step(self, state: WorkflowState, step: str, agent: str, label: str, tool: Optional[str] = None):
        event = TraceEvent(step=step, agent=agent, status="running", label=label, tool=tool)
        state.trace.append(event)
        self._emit({"type": "step", **event.model_dump()})
        started = time.perf_counter()

        def finish(status: str = "done", detail: str = "") -> None:
            event.status, event.detail = status, detail
            event.ms = round((time.perf_counter() - started) * 1000, 1)
            self._emit({"type": "step", **event.model_dump()})

        return finish

    def _tool(self, state: WorkflowState, name: str, args: Dict[str, Any], *, retries: int = 1):
        if name not in state.selected_tools:
            state.selected_tools.append(name)
        outcome = call_tool(name, self.ctx, args)
        while not outcome.ok and outcome.error_code == "TOOL_FAILED" and retries > 0:
            retries -= 1
            outcome = call_tool(name, self.ctx, args)
        return outcome

    # ----------------------------------------------------------------- run

    def run(self, req: AgentAskRequest) -> Dict[str, Any]:
        started = time.perf_counter()
        state = WorkflowState(user_query=req.question.strip(), user_id=self.ctx.contact or "anonymous",
                              conversation_context=list(req.history[-4:]))

        done = self._step(state, "understand", "Intent", "Understanding your question")
        intent, usage = classify_intents(state.user_query, self.ctx.profile, router=self.router)
        self.llm_calls += usage.get("llm_calls", 0)
        state.detected_intents = list(intent.intents)
        done(detail=f"{' + '.join(intent.intents)} ({intent.method})")

        if self._direct(intent, req):
            response = self._run_direct(state, req, intent)
        else:
            response = self._run_plan(state, req, intent)

        total_ms = round((time.perf_counter() - started) * 1000, 1)
        response["took_ms"] = total_ms
        response["agent"] = {
            "intents": state.detected_intents,
            "intent_method": intent.method,
            "plan": [s.model_dump() for s in state.execution_plan],
            "tools": state.selected_tools,
            "trace": [e.model_dump() for e in state.trace],
            "verification": state.verification_result.model_dump() if state.verification_result else None,
            "document": state.document.model_dump() if state.document else None,
            "missing_information": state.missing_information,
            "comparison": (state.agent_results["comparison"].model_dump()
                           if isinstance(state.agent_results.get("comparison"), ComparisonResult) else None),
            "guidance_items": ([i.model_dump() for i in state.agent_results["guidance"].items]
                               if isinstance(state.agent_results.get("guidance"), GuidanceResult) else []),
            "updates": state.agent_results.get("updates"),
            "impact": _impact_view(state.agent_results.get("impact")),
            "clarification": response.pop("_clarification", None),
            "metrics": {
                "total_ms": total_ms, "llm_calls": self.llm_calls,
                "prompt_tokens": self.tokens["prompt"], "completion_tokens": self.tokens["completion"],
                "tool_calls": len(self.ctx.calls),
                "tool_errors": [c["error_code"] for c in self.ctx.calls if not c["ok"]],
                "tool_ms": round(sum(c["ms"] for c in self.ctx.calls), 1),
            },
        }
        state.final_response = response
        # One line, no question text and no profile values.
        logger.info("agent intents=%s tools=%d llm_calls=%d tokens=%d+%d ms=%.0f verification=%s",
                    ",".join(state.detected_intents), len(self.ctx.calls), self.llm_calls,
                    self.tokens["prompt"], self.tokens["completion"], total_ms,
                    state.verification_result.status if state.verification_result else "-")
        return response

    @staticmethod
    def _direct(intent: IntentResult, req: AgentAskRequest) -> bool:
        intents = set(intent.intents)
        if intents <= _DIRECT:
            return True
        # "Am I eligible for PM-USP?" -- a curated scheme by name, no document:
        # the persona rules answer it, exactly as before.
        return (intents == {"eligibility"} and not req.document_id
                and curated_scheme_named(req.question) is not None)

    # --------------------------------------------------------- direct path

    def _record_generation(self, response: Dict[str, Any]) -> None:
        if response.get("generation_mode") == "llm":
            self.llm_calls += 1
            gen = ((response.get("diagnostics") or {}).get("generation") or {})
            self.tokens["prompt"] += int(gen.get("prompt_tokens") or 0)
            self.tokens["completion"] += int(gen.get("completion_tokens") or 0)

    def _run_direct(self, state: WorkflowState, req: AgentAskRequest, intent: IntentResult) -> Dict[str, Any]:
        kind = intent.intents[0]
        label = {"conversation": "Preparing a reply", "memory": "Reading what you told me",
                 "scheme_discovery": "Matching schemes to your profile"}.get(
            kind, "Searching policy documents and writing a grounded answer")
        state.execution_plan = [PlanStep(id="answer", agent="Retrieval/RAG" if kind == "question" else "Conversation",
                                         tool="ask_pipeline", purpose=label)]
        done = self._step(state, "answer", "Retrieval/RAG" if kind == "question" else "Conversation", label)
        try:
            response = self.answer({
                "question": state.user_query, "history": state.conversation_context,
                "document_id": req.document_id, "personalize": req.personalize,
                "external": req.external, "top_k": req.top_k,
            })
        except Exception as exc:  # noqa: BLE001
            done("failed", type(exc).__name__)
            raise
        self._record_generation(response)
        done(detail=_answer_detail(response))
        if response.get("citations"):
            self._verify(state, response, [])
        else:
            state.verification_result = VerificationResult(status="nothing_to_verify")
        return response

    # ----------------------------------------------------------- full plan

    def _resolve_document(self, state: WorkflowState, req: AgentAskRequest, intent: IntentResult) -> List[DocumentRef]:
        done = self._step(state, "document", "Supervisor", "Identifying the document", "search_documents")
        outcome = self._tool(state, "search_documents", {"query": state.user_query[:500], "limit": 50})
        docs: List[DocumentRef] = list(outcome.output.documents) if outcome.ok else []
        chosen: Optional[DocumentRef] = None
        why = ""
        by_id = {d.document_id: d for d in docs}
        if req.document_id and req.document_id in by_id:
            chosen, why = by_id[req.document_id], "the document this chat is about"
        elif docs and docs[0].score >= 0.34 and not (intent.refers_to_context and req.context_document_id in by_id)                 and (len(docs) == 1 or docs[0].score > docs[1].score):
            chosen, why = docs[0], "named in your question"
        elif req.context_document_id and req.context_document_id in by_id:
            chosen, why = by_id[req.context_document_id], "the document we were just discussing"
        elif len(docs) == 1:
            chosen, why = docs[0], "your only document"
        elif "compare" in intent.intents and sum(d.version_count > 1 for d in docs) == 1:
            chosen = next(d for d in docs if d.version_count > 1)
            why = "your only document with more than one version"
        state.document = chosen
        done(detail=f"{chosen.title} — {why}" if chosen else f"not identified ({len(docs)} documents available)")
        return docs

    def _run_plan(self, state: WorkflowState, req: AgentAskRequest, intent: IntentResult) -> Dict[str, Any]:
        intents = list(intent.intents)
        needs_doc = "compare" in intents or ("eligibility" in intents and curated_scheme_named(req.question) is None)
        docs = self._resolve_document(state, req, intent)
        doc = state.document

        if needs_doc and doc is None:
            return self._clarify(state, intents, docs)

        stated = {f.key: f.value for f in (extract_facts(state.user_query) or extract_facts(intent.normalized_text))}
        memory = self._propose_facts(state.user_query, intent)
        state.execution_plan = _plan(intents, doc)
        self._emit({"type": "plan", "plan": [s.model_dump() for s in state.execution_plan]})

        # ---- Retrieval agent: evidence once, shared by the specialists.
        scope = [doc.document_id] if doc else []
        queries: Dict[str, str] = {}
        if "eligibility" in intents:
            queries["eligibility"] = f"{intent.sub_questions.get('eligibility', '')} {_ELIGIBILITY_QUERY}"
        if "guidance" in intents:
            queries["guidance"] = f"{intent.sub_questions.get('guidance', '')} {_GUIDANCE_QUERY}"
        if queries:
            done = self._step(state, "retrieve", "Retrieval/RAG", "Searching policy documents",
                              "retrieve_policy_evidence")
            with ThreadPoolExecutor(max_workers=len(queries)) as pool:
                futures = {k: pool.submit(self._tool, state, "retrieve_policy_evidence",
                                          {"query": q.strip()[:1000], "document_ids": scope, "top_k": 8})
                           for k, q in queries.items()}
                for key, future in futures.items():
                    outcome = future.result()
                    state.retrieved_evidence[key] = list(outcome.output.passages) if outcome.ok else []
            found = sum(len(v) for v in state.retrieved_evidence.values())
            pages = sorted({p.page_start for v in state.retrieved_evidence.values() for p in v})
            done(detail=f"{found} clauses found" + (f" on pages {', '.join(map(str, pages[:8]))}" if pages else ""))

        # ---- Specialists, independent of each other, run side by side.
        jobs: Dict[str, Callable[[], Any]] = {}
        if "eligibility" in intents:
            jobs["eligibility"] = lambda: self._eligibility(state, doc, stated)
        if "compare" in intents:
            jobs["comparison"] = lambda: self._comparison(state, doc, intent)
        if "guidance" in intents:
            jobs["guidance"] = lambda: self._guidance(state, doc)
        narrative_q = " ".join(intent.sub_questions.get(k, "") for k in ("question", "guidance")).strip()
        if "impact" in intents:
            # What a change means for the reader comes from the impact engine
            # (deterministic verdicts, checked explanation), never from the model
            # re-reading the new version as if its rules were changes.
            jobs["impact"] = lambda: self._impact(state, doc, intent)
            narrative_q = intent.sub_questions.get("guidance", "").strip()
        if narrative_q:
            jobs["narrative"] = lambda: self._narrative(state, req, doc, narrative_q)
        if "updates" in intents:
            jobs["updates"] = lambda: self._updates(state, doc)
        if "discover" in intents:
            jobs["discovery"] = lambda: self._discovery(state)
        with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
            futures = {k: pool.submit(fn) for k, fn in jobs.items()}
            for key, future in futures.items():
                try:
                    state.agent_results[key] = future.result()
                except Exception as exc:  # noqa: BLE001 - one agent failing does not sink the rest
                    logger.exception("agent %s failed", key)
                    state.missing_information.append(f"The {key} step failed ({type(exc).__name__}).")

        narrative: Dict[str, Any] = state.agent_results.get("narrative") or {}
        guidance = state.agent_results.get("guidance")
        if (narrative and not narrative.get("sufficient_evidence")
                and isinstance(guidance, GuidanceResult) and guidance.items):
            # The written answer declined but quoted guidance exists: the
            # decline, and the sources it listed, are not shown or verified.
            narrative = {}
        impact = state.agent_results.get("impact") or {}
        if (impact.get("explanation") or {}).get("text"):
            # The impact explanation's citations are verified like any other:
            # one that fails the clause/page/quote check is removed before display.
            text, cites = _impact_answer(impact["explanation"])
            checked = {"answer": text, "citations": cites}
            self._verify(state, {**narrative, "answer": f"{narrative.get('answer') or ''}\n{text}",
                                 "citations": list(narrative.get("citations") or []) + cites}, [])
            kept = {c.clause_id for c in (state.verification_result.citation_checks if state.verification_result else [])
                    if c.ok}
            checked["citations"] = [c for c in cites if c["clause_id"] in kept]
            state.agent_results["impact_answer"] = checked
        else:
            self._verify(state, narrative, state.retrieved_evidence.get("eligibility", []))
        return self._compose(state, intents, narrative, memory)

    # --------------------------------------------------------- specialists

    def _eligibility(self, state: WorkflowState, doc: Optional[DocumentRef], stated: Dict[str, str]):
        done = self._step(state, "eligibility", "Eligibility", "Checking eligibility", "evaluate_eligibility")
        named = curated_scheme_named(state.user_query)
        outcome = self._tool(state, "evaluate_eligibility", {
            "scheme_id": named.id if named else None,
            "document_id": doc.document_id if doc else None,
            "document_title": doc.title if doc else None,
            "stated_facts": stated,
            "evidence": [p.model_dump() for p in state.retrieved_evidence.get("eligibility", [])][:40],
        })
        if not outcome.ok:
            done("failed", outcome.error or "")
            return None
        result: EligibilityResult = outcome.output
        for q in result.questions:
            state.missing_information.append(q["question"])
        counts = {s: sum(1 for c in result.conditions if c.status == s)
                  for s in ("SATISFIED", "NOT_SATISFIED", "UNKNOWN", "NEEDS_VERIFICATION")}
        done(detail=f"{result.overall.replace('_', ' ')} — " + ", ".join(
            f"{v} {k.lower().replace('_', ' ')}" for k, v in counts.items() if v) + f" ({result.source.replace('_', ' ')})")
        return result

    def _comparison(self, state: WorkflowState, doc: Optional[DocumentRef], intent: IntentResult):
        done = self._step(state, "compare", "Comparison", "Comparing policy versions", "compare_policy_versions")
        outcome = self._tool(state, "compare_policy_versions",
                             {"document_id": doc.document_id if doc else None, "years": intent.years[:4], "max_rows": 12})
        if not outcome.ok:
            done("failed", outcome.error or "")
            return ComparisonResult(status="failed", message=outcome.error or "")
        result: ComparisonResult = outcome.output
        if result.status == "compared":
            b, c = result.base_version or {}, result.compare_version or {}
            done(detail=f"{b.get('version_label') or b.get('version_id')} → {c.get('version_label') or c.get('version_id')}: "
                        f"{len(result.rows)} verified change rows, {result.rejected} rejected")
        else:
            done("skipped", result.message)
        return result

    def _guidance(self, state: WorkflowState, doc: Optional[DocumentRef]):
        done = self._step(state, "guidance", "Guidance", "Finding documents, steps and deadlines",
                          "get_application_guidance")
        outcome = self._tool(state, "get_application_guidance", {
            "document_id": doc.document_id if doc else None,
            "evidence": [p.model_dump() for p in state.retrieved_evidence.get("guidance", [])][:40]})
        if not outcome.ok:
            done("failed", outcome.error or "")
            return None
        result: GuidanceResult = outcome.output
        kinds = {k: sum(1 for i in result.items if i.kind == k) for k in ("document", "step", "deadline")}
        done(detail=", ".join(f"{v} {k}{'s' if v != 1 else ''}" for k, v in kinds.items()) + " quoted")
        return result

    def _narrative(self, state: WorkflowState, req: AgentAskRequest, doc: Optional[DocumentRef], question: str):
        done = self._step(state, "write", "Retrieval/RAG", "Writing a grounded answer", "ask_pipeline")
        response = self.answer({
            "question": question[:2000], "history": state.conversation_context,
            "document_id": doc.document_id if doc else req.document_id,
            # Persona rules are handled by the Eligibility agent, not here.
            "personalize": False, "external": req.external and doc is None, "top_k": req.top_k,
        })
        self._record_generation(response)
        done(detail=_answer_detail(response))
        return response

    def _impact(self, state: WorkflowState, doc: Optional[DocumentRef], intent: IntentResult):
        label = ("Checking what the changes mean for "
                 + (f"{intent.as_group.lower()}s in {intent.as_state}" if intent.as_group and intent.as_state else "you"))
        done = self._step(state, "impact", "Impact", label, "assess_user_policy_impact")
        args = {"document_id": doc.document_id if doc else None, "years": intent.years[:4], "max_items": 8,
                "as_group": intent.as_group, "as_state": intent.as_state}
        outcome = self._tool(state, "assess_user_policy_impact", args)
        if not outcome.ok:
            done("failed" if outcome.error_code != "SINGLE_VERSION" else "skipped", outcome.error or "")
            return {"error": outcome.error, "code": outcome.error_code}
        assessed = outcome.output.model_dump()
        for k in ("llm_calls", "prompt_tokens", "completion_tokens"):
            if k == "llm_calls":
                self.llm_calls += int((assessed.get("usage") or {}).get(k, 0))
            else:
                self.tokens["prompt" if k == "prompt_tokens" else "completion"] += int((assessed.get("usage") or {}).get(k, 0))
        c = assessed.get("counts") or {}
        done(detail=f"{c.get('DIRECT_IMPACT', 0)} direct, {c.get('POSSIBLE_IMPACT', 0)} possible, "
                    f"{c.get('NO_DEMONSTRATED_IMPACT', 0)} not shown to apply, {c.get('INSUFFICIENT_EVIDENCE', 0)} "
                    f"without enough evidence (rules, no model)")
        explain = self._step(state, "impact_explain", "Impact", "Explaining it in plain words", "explain_policy_impact")
        result = self._tool(state, "explain_policy_impact", {k: v for k, v in args.items() if k != "max_items"})
        explanation = result.output.model_dump() if result.ok else {"text": "", "status": "failed", "markers": {}}
        usage = explanation.get("usage") or {}
        self.llm_calls += int(usage.get("llm_calls", 0))
        self.tokens["prompt"] += int(usage.get("prompt_tokens", 0))
        self.tokens["completion"] += int(usage.get("completion_tokens", 0))
        explain(detail={"verified": "written by the model; every check passed",
                        "rules": "written by rules (no model in use)",
                        "rules_fallback": "the model's draft failed a check; rules wrote it instead"}.get(
                            explanation.get("status"), explanation.get("status") or ""))
        return {"assessed": assessed, "explanation": explanation}

    def _discovery(self, state: WorkflowState):
        """Search official government sites. Finds candidates only: nothing is verified or added here."""
        done = self._step(state, "discover", "Discovery", "Searching official government sites", "discover_documents")
        from backend.app.discovery.service import DiscoveryError, DiscoveryService

        query = re.sub(r"\b(?:please|can you|could you|find|search(?: for)?|look(?:ing)? for|look up|get me|"
                       r"download|me|the|official|pdf)\b", " ", state.user_query, flags=re.I)
        query = re.sub(r"\s+", " ", query).strip(" ?.") or state.user_query
        try:
            result = DiscoveryService(self.ctx.url).discover(query[:200], self.ctx.contact)
        except DiscoveryError as exc:
            done("failed", exc.code)
            return {"error": exc.message, "results": []}
        if "discover_documents" not in state.selected_tools:
            state.selected_tools.append("discover_documents")
        done(detail=f"{len(result['results'])} official documents found")
        return {"query": result["query"], "results": result["results"][:6], "providers": result["providers"],
                "note": result["note"]}

    def _updates(self, state: WorkflowState, doc: Optional[DocumentRef]):
        done = self._step(state, "updates", "Policy Watch", "Checking policy updates", "check_policy_updates")
        outcome = self._tool(state, "check_policy_updates", {"document_id": doc.document_id if doc else None})
        if not outcome.ok:
            done("failed", outcome.error or "")
            return None
        out = outcome.output.model_dump()
        done(detail=f"{len(out['follows'])} followed, {out['unread']} unread alerts")
        return out

    # ------------------------------------------------------------ verifier

    def _verify(self, state: WorkflowState, response: Dict[str, Any], eligibility_evidence: List[EvidencePassage]):
        done = self._step(state, "verify", "Verification", "Verifying evidence", "verify_citations")
        citations = list(response.get("citations") or [])
        eligibility = state.agent_results.get("eligibility")
        quoted = []
        if isinstance(eligibility, EligibilityResult) and eligibility.source == "document_conditions":
            quoted = [{"clause_id": c.clause_id, "document_id": c.document_id, "page_number": c.page,
                       "quote": c.quote, "marker": f"condition:{c.id}"}
                      for c in eligibility.conditions if c.clause_id and c.quote]
        guidance = state.agent_results.get("guidance")
        if isinstance(guidance, GuidanceResult):
            quoted += [{"clause_id": i.clause_id, "document_id": i.document_id, "page_number": i.page,
                        "quote": i.text, "marker": f"guidance:{n}"} for n, i in enumerate(guidance.items)]
        outcome = self._tool(state, "verify_citations", {
            "answer": str(response.get("answer") or "")[:20000],
            "citations": (citations + quoted)[:40],
            "evidence": [p.model_dump() for p in eligibility_evidence][:60],
            "context_texts": [str(p.get("text") or "")[:8000] for p in (response.get("passages") or [])][:40],
        })
        if not outcome.ok:
            state.verification_result = VerificationResult(status="unverified", problems=[outcome.error or ""])
            done("failed", outcome.error or "")
            return
        result: VerificationResult = outcome.output
        state.verification_result = result
        bad = {c.clause_id for c in result.citation_checks if not c.ok}
        if bad and citations:
            # A citation that fails the independent check is not shown.
            response["citations"] = [c for c in citations if c.get("clause_id") not in bad]
            response.setdefault("warnings", []).append(
                f"{len(citations) - len(response['citations'])} citation(s) failed verification and were removed.")
        if isinstance(guidance, GuidanceResult) and bad:
            guidance.items = [i for i in guidance.items if i.clause_id not in bad]
        comp = state.agent_results.get("comparison")
        extra = ""
        if isinstance(comp, ComparisonResult) and comp.status == "compared":
            extra = f"; {len(comp.rows)} change rows verified against both versions"
        done("done" if result.status in ("verified", "nothing_to_verify") else "failed",
             f"{result.valid}/{result.checked} references verified{extra}"
             + (f"; {len(result.problems)} problem(s)" if result.problems else ""))

    # ------------------------------------------------------------- compose

    def _propose_facts(self, question: str, intent: IntentResult) -> Optional[Dict[str, Any]]:
        if not self.ctx.contact or self.ctx.fact_store is None:
            return None
        facts = extract_facts(question) or extract_facts(intent.normalized_text)
        proposed = []
        for fact in facts:
            try:
                if self.ctx.fact_store.propose(self.ctx.contact, fact.key, fact.value, fact.said):
                    proposed.append(fact.to_dict())
            except Exception as exc:  # noqa: BLE001
                logger.warning("memory unavailable (%s)", type(exc).__name__)
                break
        return {"proposed": proposed} if proposed else None

    def _clarify(self, state: WorkflowState, intents: List[str], docs: List[DocumentRef]) -> Dict[str, Any]:
        done = self._step(state, "clarify", "Supervisor", "Asking which document you mean")
        choices = [d for d in docs if "compare" not in intents or d.version_count > 1] or docs
        if not docs:
            text = ("You have no documents yet. Add the scheme's official PDF through Add Document, "
                    "then ask me again.")
        elif "compare" in intents and not any(d.version_count > 1 for d in docs):
            text = ("None of your documents has two versions stored, so there is nothing to compare yet. "
                    "Upload the newer issue as a new version of the same document (Policy Watch → "
                    "\"A new issue arrived\").")
            choices = []
        else:
            text = "Which document do you mean? Pick one and I will run the same question on it."
        state.missing_information.append("Which document the question is about.")
        state.verification_result = VerificationResult(status="nothing_to_verify")
        done(detail=f"{len(choices)} candidate documents")
        return {"kind": "clarification", "question": state.user_query, "answer": text, "status": "conversation",
                "sufficient_evidence": False, "generation_mode": "none", "retrieval_strategy": "none",
                "citations": [], "passages": [], "warnings": [],
                "_clarification": {"choices": [d.model_dump() for d in choices[:8]]}}

    def _compose(self, state: WorkflowState, intents: List[str], narrative: Dict[str, Any],
                 memory: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        parts: List[str] = []
        eligibility = state.agent_results.get("eligibility")
        comparison = state.agent_results.get("comparison")
        guidance = state.agent_results.get("guidance")
        updates = state.agent_results.get("updates")
        doc = state.document

        impact = state.agent_results.get("impact") or {}
        impact_citations: List[Dict[str, Any]] = []
        checked = state.agent_results.get("impact_answer")
        if checked:
            impact_citations = checked["citations"]
            parts.append(checked["answer"])
        elif impact.get("error"):
            parts.append(impact["error"])
        if isinstance(eligibility, EligibilityResult):
            parts.append(f"Eligibility — {eligibility.scheme}: {eligibility.summary}")
        has_items = isinstance(guidance, GuidanceResult) and bool(guidance.items)
        if narrative.get("answer") and (narrative.get("sufficient_evidence") or not has_items):
            parts.append(str(narrative["answer"]).strip())
        elif has_items:
            parts.append("What the document says about applying (quoted below with pages).")
        elif "guidance" in intents:
            parts.append("I could not find required documents, application steps or deadlines in "
                         + (f"“{doc.title}”." if doc else "your documents."))
        if isinstance(comparison, ComparisonResult):
            if comparison.status == "compared":
                tiers = (comparison.counts or {}).get("tiers") or {}
                key = tiers.get("important", 0)
                review = tiers.get("needs_review", 0)
                rest = tiers.get("administrative", 0) + tiers.get("minor", 0)
                if key or review:
                    text = (f"The newer version has {key} notable change{'s' if key != 1 else ''}"
                            + (f" and {review} that need{'s' if review == 1 else ''} a closer look" if review else "")
                            + (f"; the other {rest} are administrative or wording updates." if rest else "."))
                else:
                    text = "Only administrative or wording updates were found between the two versions."
                parts.append(text + " Each change below was checked against both versions.")
            else:
                parts.append(comparison.message or "The versions could not be compared.")
        if isinstance(updates, dict):
            unread = updates.get("unread", 0)
            parts.append(f"You have {unread} unread policy update(s)." + (" Open What changed to read them."
                                                                        if unread else ""))
        discovery = state.agent_results.get("discovery")
        if isinstance(discovery, dict):
            found = discovery.get("results") or []
            if discovery.get("error"):
                parts.append(discovery["error"])
            elif found:
                in_lib = sum(1 for r in found if r.get("in_library"))
                parts.append(f"I found {len(found)} document{'s' if len(found) != 1 else ''} on official government "
                             "sites (listed below with their source). Being found is not the same as verified: "
                             "choose one and BodhSetu will check the file itself before adding it to your Library."
                             + (f" {in_lib} of them {'is' if in_lib == 1 else 'are'} already in your Library."
                                if in_lib else ""))
            else:
                web = (discovery.get("providers") or {}).get("tavily")
                parts.append("I could not find a matching document on the official sites I can search"
                             + ("." if web in ("ok", "cached") else
                                " (only BodhSetu's curated list of official sources was searched).")
                             + " You can also upload a PDF you already have.")
        questions = [q for q in state.missing_information if q.endswith("?")]
        if questions:
            parts.append("To finish the eligibility check, tell me: " + questions[0])
        if not parts:
            parts.append("I could not answer that from your documents.")

        cards = [_eligibility_card(eligibility, doc)] if isinstance(eligibility, EligibilityResult) else []
        sufficient = bool(narrative.get("sufficient_evidence")) or bool(cards) or bool(
            isinstance(discovery, dict) and discovery.get("results")) or (
            isinstance(comparison, ComparisonResult) and comparison.status == "compared") or bool(
            isinstance(guidance, GuidanceResult) and guidance.items)
        return {
            "kind": "agent",
            "question": state.user_query,
            "answer": "\n\n".join(parts),
            "status": "answered" if sufficient else "insufficient_evidence",
            "sufficient_evidence": sufficient,
            "generation_mode": narrative.get("generation_mode") or ("rules" if cards else "none"),
            "generation_model": narrative.get("generation_model"),
            "retrieval_strategy": narrative.get("retrieval_strategy") or "hybrid",
            "retrieval_components": narrative.get("retrieval_components") or [],
            "citations": (narrative.get("citations") or []) + impact_citations,
            "passages": narrative.get("passages") or [],
            "warnings": list(narrative.get("warnings") or []),
            "eligibility": cards,
            "memory": memory,
            "personalization": narrative.get("personalization") or {},
            "external": narrative.get("external") or {},
            "discovery": discovery if isinstance(discovery, dict) else None,
        }


_IMPACT = re.compile(r"\b(?:affect|affects|impact|concern|concerns|relevant|apply to me|applies to me|"
                     r"matter|mean for me|asar|farak padega)\b", re.IGNORECASE)


def _impact_paragraph(comparison: ComparisonResult, profile: Dict[str, str]) -> str:
    """'Does any of it affect me?' from the rows' evidence-based relevance only."""
    counts = (comparison.counts or {}).get("relevance") or {}
    if not (profile or {}).get("primary_occupation"):
        return ("**What this means for you:** I can't tell yet. Add your occupation and state to your "
                "profile, and each change will show whether it may concern you.")
    maybe = counts.get("direct", 0) + counts.get("possible", 0)
    other = counts.get("not_specific", 0)
    indirect = counts.get("indirect", 0)
    unknown = counts.get("cannot_determine", 0)
    first = next((r.get("headline") for r in comparison.rows
                  if (r.get("relevance") or {}).get("level") in ("direct", "possible")
                  and r.get("tier") in ("important", "needs_review")), None)
    lines = ["**What this means for you:**"]
    if maybe:
        total = sum(counts.values())
        lines.append(f"{maybe} of the {total} change{'s' if total != 1 else ''} worth reading may concern people like you"
                     + (f", for example: {first}." if first else ".")
                     + " Whether one applies to you depends on the conditions in that passage, so open it before relying on it.")
    else:
        lines.append("None of the notable changes is about people like you specifically.")
    rest = []
    if other:
        rest.append(f"{other} name only other states or other groups")
    if indirect:
        rest.append(f"{indirect} change how officials or institutions run the scheme")
    if unknown:
        rest.append(f"{unknown} cannot be judged from your profile")
    if rest:
        lines.append("Of the others, " + "; ".join(rest) + ".")
    return "\n".join(lines)


def _impact_answer(explanation: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
    """[E1] markers become [S1] citations, each pointing at a verified clause and page."""
    markers = explanation.get("markers") or {}
    citations, mapping = [], {}
    for n, (marker, ref) in enumerate(sorted(markers.items(), key=lambda kv: int(kv[0][1:])), start=1):
        if not ref.get("clause_id") or not ref.get("quote"):
            continue
        mapping[marker] = f"S{n}"
        citations.append({"marker": f"S{n}", "document_id": ref["document_id"], "version_id": ref["version_id"],
                          "clause_id": ref["clause_id"], "page_start": ref.get("page"), "page_end": ref.get("page"),
                          "page_number": ref.get("page"), "quote": ref["quote"], "document_title": ref.get("headline"),
                          "verification_status": "STRICT_VERBATIM", "source_kind": "impact"})
    text = re.sub(r"\[(E\d+)\]", lambda m: f"[{mapping[m.group(1)]}]" if m.group(1) in mapping else "",
                  explanation.get("text") or "")
    return text, citations


def _impact_view(result: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not result or result.get("error"):
        return {"error": result.get("error")} if result else None
    a = result.get("assessed") or {}
    return {"counts": a.get("counts"), "missing": a.get("missing"), "results": a.get("results"),
            "hypothetical": a.get("hypothetical"), "profile_used": a.get("profile_used"),
            "explanation_status": (result.get("explanation") or {}).get("status")}


def _plan(intents: List[str], doc: Optional[DocumentRef]) -> List[PlanStep]:
    steps = [PlanStep(id="understand", agent="Intent", purpose="Classify the request")]
    steps.append(PlanStep(id="document", agent="Supervisor", tool="search_documents",
                          purpose=f"Use “{doc.title}”" if doc else "Search all your documents"))
    if "eligibility" in intents or "guidance" in intents:
        steps.append(PlanStep(id="retrieve", agent="Retrieval/RAG", tool="retrieve_policy_evidence",
                              purpose="Hybrid search for the relevant clauses", depends_on=["document"]))
    if "eligibility" in intents:
        steps.append(PlanStep(id="eligibility", agent="Eligibility", tool="evaluate_eligibility",
                              purpose="Check each condition by rules", depends_on=["retrieve"]))
    if "compare" in intents:
        steps.append(PlanStep(id="compare", agent="Comparison", tool="compare_policy_versions",
                              purpose="Align the latest two versions and verify each change", depends_on=["document"]))
    if "guidance" in intents:
        steps.append(PlanStep(id="guidance", agent="Guidance", tool="get_application_guidance",
                              purpose="Quote documents, steps and deadlines", depends_on=["retrieve"]))
    if "question" in intents or "guidance" in intents:
        steps.append(PlanStep(id="write", agent="Retrieval/RAG", tool="ask_pipeline",
                              purpose="Write a grounded answer with citations", depends_on=["document"]))
    if "impact" in intents:
        steps.append(PlanStep(id="impact", agent="Impact", tool="assess_user_policy_impact",
                              purpose="Extract each change's impact and match it to the reader by rules",
                              depends_on=["document"]))
        steps.append(PlanStep(id="impact_explain", agent="Impact", tool="explain_policy_impact",
                              purpose="Explain the verdicts in plain words (checked)", depends_on=["impact"]))
    if "updates" in intents:
        steps.append(PlanStep(id="updates", agent="Updates", tool="check_policy_updates",
                              purpose="Read your policy updates"))
    if "discover" in intents:
        steps.append(PlanStep(id="discover", agent="Discovery", tool="discover_documents",
                              purpose="Search official government sites (found, not yet verified)"))
    steps.append(PlanStep(id="verify", agent="Verification", tool="verify_citations",
                          purpose="Re-check every citation and quote against the stored clauses",
                          depends_on=[s.id for s in steps if s.id not in ("understand", "document")]))
    return steps


def _answer_detail(response: Dict[str, Any]) -> str:
    cites = len(response.get("citations") or [])
    mode = response.get("generation_mode")
    status = response.get("status")
    if status in ("conversation",):
        return "answered without searching"
    if not response.get("sufficient_evidence"):
        return "declined: the documents do not answer this" if status != "answered" else "the model found no answer in the passages"
    return f"{cites} citation(s), {'model-written' if mode == 'llm' else mode}"


_OUTCOME = {"SATISFIED": "met", "NOT_SATISFIED": "not_met", "UNKNOWN": "unknown", "NEEDS_VERIFICATION": "verify"}


def _eligibility_card(result: EligibilityResult, doc: Optional[DocumentRef]) -> Dict[str, Any]:
    """The Ask page's existing card shape, plus the four-way condition status."""
    link = result.url
    if not link and result.document_id:
        link = f"document.html?document_id={result.document_id}"
    return {
        "short": result.scheme, "title": result.title, "status": (
            "needs_info" if result.overall == "no_conditions_found" else result.overall),
        "summary": result.summary, "source": result.source,
        "as_of": result.as_of or (f"Read from “{doc.title}”" if doc else ""), "url": link,
        "questions": result.questions, "unchecked": [],
        "checks": [{
            "label": c.label if c.status != "NEEDS_VERIFICATION" or not c.quote else "Check this condition yourself",
            "outcome": _OUTCOME[c.status], "condition_status": c.status, "your_value": c.your_value,
            "value_from": c.value_from, "quote": c.quote or c.label, "page": c.page, "caveat": c.caveat,
            "clause_id": c.clause_id, "document_id": c.document_id, "ask": c.ask,
        } for c in result.conditions],
    }
