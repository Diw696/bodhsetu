# Policy Discovery, the Supervisor audit trail, evidence checks and model fallback

Written 2026-12-01. Status labels follow CLAUDE.md §0.

## 1. Policy Discovery — `backend/app/discovery/` `[IMPLEMENTED]`

| Step | Where | What it does |
|---|---|---|
| Search | `search.py` | Curated registry (`rag_module/external/registry.py`, 14 human-read sources) always; Tavily web search restricted to `gov.in`, `nic.in`, `rbi.org.in`, `nabard.org` when `TAVILY_API_KEY` is set. Only the search words are sent. 6 h cache per query; 20 searches / 10 min per account. |
| Filter | `official.py` | Only https URLs on `*.gov.in`, `*.nic.in`, RBI, NABARD survive. Look-alike hosts, credentials in URLs and non-default ports are refused. |
| Verify | `service.verify` | Fetches through an SSRF guard: every hop's host must be official and every resolved address must be globally routable, redirects are followed by hand (max 3), 15 MB cap while streaming, TLS verification on. It confirms a real PDF with readable text and reads the title, the document's own date ("dated …", "Date:"), the reference number and the issuer from its first pages. A web page is searched for official PDF attachments. |
| Add | `service.add` | Uses the existing `ingest_pdf_bytes`, either as a new document or attached as a newer version of a document the person already has (D-9: a person decides). A file already stored by checksum is linked to the account, not re-ingested. |

Status lifecycle (`discovered_documents.status`): `DISCOVERED` → `VERIFIED` → `PROCESSED`, or `PENDING_VERIFICATION` (unreachable, or an HTML page), or `REJECTED` (with a reason). `SUPERSEDED` is reserved and never inferred. A search result is never "verified" because it was found, and nothing is called "the latest version".

Metadata basis is recorded per field (`authority_basis`: registry / domain / document_text; `date_basis`). A search engine's crawl date is shown only as a hint, never stored as the policy date.

**Known limits:** discovery is search-driven, not monitoring. There is no data.gov.in or API Setu integration (no key, and their catalogues do not serve policy PDFs). HTML pages cannot be ingested; only their linked PDFs can. DNS rebinding between the address check and the connection is not closed.

## 2. Supervisor audit trail — `backend/app/supervisor/` `[IMPLEMENTED]`

Coordination stays where each workflow already runs: Ask in `agents/orchestrator.Supervisor`, impact in `impact/pipeline.run_pipeline`, discovery in `discovery/service`. Each hands one `RunRecord` to `record_run`, so `/admin.html` shows all three in one shape. Each record holds: request id, account reference, intents, steps (name, agent, status, ms, tool, schemas), models, verification, failure, duration, model calls and tokens.

Privacy: `account_ref` is a salted SHA-256 prefix, never the contact. Step free-text detail is dropped. Event detail is filtered to an allowlist of ids, counts and statuses. Nothing records question text, profile values, tokens or keys. Recording never fails a request.

Events: `document_uploaded`, `document_discovered`, `document_verified`, `document_ingested`, `question_asked`, `impact_requested`, `profile_updated` (key only), `citation_check_failed`.

Admin access: `NIYAMSETU_ADMIN_CONTACTS` (comma-separated). Everyone else gets a 404.

No LangGraph or CrewAI: the flows are shallow fixed DAGs, already typed and traced.

## 3. Evidence checks on Ask citations — `backend/app/ask/evidence.py` `[IMPLEMENTED]`

Every citation gains `evidence_id` (`EV-<clause id>`), stored provenance (official URL, issuer, publication date, original file name) and four deterministic checks:

* `source_exists`
* `location_verified` (cited page within the clause's stored range)
* `quote_verified` (verbatim / normalised, from the existing verifier)
* `claim_supported` (word overlap between the sentence carrying the marker and the clause). This is a cheap catch for a citation on the wrong sentence, **not** proof that a paraphrase is right.

## 4. Model fallback — `rag_module/generation/providers.py` `[IMPLEMENTED, live call NOT verified]`

`FallbackProvider` tries the configured model (Groq) and on `ProviderUnavailable` / `GenerationTimeout` (quota, outage, timeout) tries Gemini once, through Gemini's OpenAI-compatible endpoint with the existing HTTP client. No SDK is added. An invalid *answer* is not retried on the other model. It is off unless `GEMINI_API_KEY` is set; `NIYAMSETU_FALLBACK_PROVIDER=off` disables it. Tests blank both keys (conftest), so no test can bill an API.

## 5. Ask: `discover` intent `[IMPLEMENTED]`

"Find the latest PM-KISAN guidelines" is routed by rules (no model call) to the Discovery agent. It lists candidates with their verification status and links to `discover.html`. It never verifies or adds anything on its own.
