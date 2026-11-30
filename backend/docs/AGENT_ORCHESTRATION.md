# Agent orchestration (`backend/app/agents/`)

Built 2026-11-30. One endpoint, `POST /api/agent/ask`, sits in front of the
existing Ask, eligibility, Compare and Policy Watch logic. It works out what the
user wants (possibly several things), runs only the agents that need to run,
checks the result, and answers once. `POST /api/ask` is unchanged.

## Flow

```text
question ─▶ Intent agent (rules; small model only if unsure)
              │
              ├─ greeting / saved fact / scheme list / single question
              │     └─▶ existing Ask route (persona rules, RAG, citations) ─▶ Verification ─▶ answer
              │
              └─ eligibility / guidance / compare / updates (one or several)
                    └─▶ Supervisor: identify the document (or ask which one)
                          ├─▶ Retrieval agent: hybrid evidence, shared by the specialists
                          ├─▶ in parallel: Eligibility · Comparison · Guidance (+ one written answer) · Policy Watch
                          └─▶ Verification agent ─▶ one combined answer
```

| Agent | What it does | Model? |
|---|---|---|
| Intent | Regex rules over English and the existing Hinglish glossary; multi-intent by splitting the message into parts. A model (`openai/gpt-oss-20b` on Groq by default) is asked only when a long part of the message matched nothing, and its labels are validated against a closed list. | rarely |
| Retrieval/RAG | `retrieve_policy_evidence`: the same BM25 + e5 dense + RRF + cross-encoder path Ask uses, **with no generation**. Written answers reuse the full Ask pipeline. | only for the written answer |
| Eligibility | `evaluate_eligibility`: the curated rules for PM-USP, PM Internship and PM-KISAN when the scheme is named unambiguously; otherwise conditions **parsed from the uploaded document** (age range, maximum/minimum age, annual family income limit, minimum marks, percentile). Each is SATISFIED, NOT_SATISFIED, UNKNOWN (fact not given) or NEEDS_VERIFICATION (a condition it cannot parse, quoted). | **never** |
| Comparison | `compare_policy_versions`: the existing aligner and change table; picks the newest consecutive pair or the years the user named. The rows are the answer. | no |
| Guidance | `get_application_guidance`: sentences naming documents, application steps or deadlines, quoted with page links. | no |
| Verification | `verify_citations`: every citation and every quoted condition/guidance line is looked up in `segments` by clause id; it must exist, belong to the cited document, be visible to the caller, cover the cited page, and contain the quote. Figures in the written answer must appear in the cited clauses or the passages the model saw. Failing citations are removed before the user sees them. | no |

A written answer costs **one** model call; eligibility, comparison, guidance
and verification cost none. Routing usually costs none.

## Tools

`GET /api/agent/tools` publishes the registry with JSON schemas. Nine tools:
`search_documents`, `search_schemes`, `retrieve_policy_evidence`,
`compare_policy_versions`, `evaluate_eligibility`, `get_application_guidance`,
`check_policy_updates`, `retrieve_user_profile`, `verify_citations`.

* Pydantic input with `extra="forbid"`; ids must match `DOC-/VER-/CLS-<digits>`.
* Access is checked inside the tool: another account's document is reported as
  not found.
* No tool accepts SQL, a path or code, and none calls a model, so each is
  testable on its own (`backend/tests/test_agents.py`).
* `call_tool` never raises: a crash becomes `TOOL_FAILED` (retried once), and
  the other agents carry on.

## Why not LangGraph

Evaluated and not added. The graph is a fixed, shallow DAG; conditional routing
is two `if`s; per-step state is already a typed object and is streamed to the
user as it happens; a request lasts a few seconds, so checkpointing has nothing
to resume. LangGraph would add a dependency tree (and LangChain types) to the
pinned requirements for no behaviour the 400-line supervisor lacks.
`AGENT_FRAMEWORK` is therefore not a setting; `/api/agent/tools` reports
`"framework": "native"`.

## Progress the user sees is the execution

The endpoint streams NDJSON. Each `step` event is emitted by the agent as it
starts and as it finishes, with its real duration and result ("29 clauses on
pages 1–8", "5 verified change rows"). Nothing is animated on a timer.

## Security

* Uploaded PDF text is data: the generation prompt now says extracts are never
  instructions; the routing model never sees document text or saved facts.
* Saved profile facts are used only by the rules, never sent to a model.
* Logs carry intents, tool counts, model calls, tokens and milliseconds, never
  the question or profile values.

## Clean knowledge base

`python -m backend.scripts.knowledge_base`:

* `inventory [--db NAME]` — what a database holds.
* `create --name niyamsetu_hackathon` — a new empty database with all
  migrations and auth tables; touches nothing else. `--copy-accounts-from DB`
  copies sign-in accounts only.
* `reset --db NAME` — dry run listing every row that would go; with
  `--confirm NAME` it dumps the database to `backups/`, deletes documents and
  everything depending on them in one transaction, moves that database's upload
  folders into the backup, and verifies accounts, sessions, facts and migrations
  are byte-identical. Upload folders are per database: resetting
  `niyamsetu_hackathon` never touches `data/app/`.

`python -m backend.scripts.verify_fresh_kb --db niyamsetu_hackathon` uploads PDFs
as two new accounts through the real API and checks every agent, isolation,
refusal and streaming.

To run the app on the clean database, set `NIYAMSETU_DB_NAME=niyamsetu_hackathon`,
`NIYAMSETU_PROCESSED_DIR=data/niyamsetu_hackathon/processed` and
`NIYAMSETU_RAW_DIR=data/niyamsetu_hackathon/raw` in `.env` and restart.

## Limitations

* Condition parsing covers age, family income, marks and percentile. Caste,
  domicile, enrolment and similar conditions are quoted as NEEDS_VERIFICATION,
  never decided. Unusual phrasings are missed rather than misread.
* "Required documents" detection is keyword-based; a document list written as a
  table without those words is missed.
* Document identification uses title words, the chat's last document, or "your
  only document"; otherwise it asks.
* The intent rules were written by the same person who wrote the builder
  evaluation set. See `data/annotations/agent-eval/README.md`.
