# NiyamSetu · BodhSetu
<div align="center">

<img src="https://capsule-render.vercel.app/api?type=waving&color=gradient&customColorList=6,11,20&height=260&section=header&text=BodhSetu&fontSize=80&fontColor=ffffff&animation=twinkling&fontAlignY=38&desc=Making%20Government%20Rules%20Easy%20to%20Understand&descAlignY=58&descSize=22" alt="BodhSetu — Making Government Rules Easy to Understand" width="100%"/>

<a href="https://git.io/typing-svg"><img src="https://readme-typing-svg.demolab.com?font=Fira+Code&weight=600&size=20&duration=3500&pause=1000&color=38BDF8&center=true&vCenter=true&width=900&lines=Complex+Government+Document+%E2%86%92+NLP+Understanding+%E2%86%92+Simple%2C+Actionable+Explanation;Simple+language+and+regional+languages;Every+answer+with+the+original+source%2Fsection" alt="Typing animation"/></a>

<br/>

![Python](https://img.shields.io/badge/Python-3.11-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-14%2B-4169E1?style=for-the-badge&logo=postgresql&logoColor=white)
![Tests](https://img.shields.io/badge/tests-1%2C562%20passing-2ea44f?style=for-the-badge)
![Groq](https://img.shields.io/badge/Groq-gpt--oss--120b-F55036?style=for-the-badge)
![NLP](https://img.shields.io/badge/NLP-RAG%20%2B%20Transformers-8A2BE2?style=for-the-badge)

</div>

<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

# BodhSetu
🚀 **Project Idea: BodhSetu — Making Government Rules Easy to Understand**

**Government policy documents you can search, ask and compare, with every answer traced back to the page it came from.**

Indian government notifications, circulars and schemes are long PDFs written in
dense official language. NiyamSetu ingests those PDFs, keeps the text of every
page, splits it into clauses, and stores it in PostgreSQL. **BodhSetu** is the web
app on top of that store. In BodhSetu you can:

- **Explore** your documents, and search inside all of them at once.
- **Read** a document as plain pages, sections and key facts.
- **Ask** a question in everyday language. The answer is written from the
  documents and cites them, and each citation is checked against the stored text
  before it is shown.
- **See what changed** between two issues of the same policy, side by side.
**BodhSetu** is an NLP-based system that reads these documents, understands the important information, detects what has changed, and explains it to people in **simple language and regional languages**.

```text
Official PDF  →  pages  →  clauses  →  PostgreSQL  →  Explore · Read · Ask · Compare
                  ↑ every output keeps:  document → page → character range
```

> College NLP project, five-person team. It is graded on real NLP experiments
> and honest evaluation, not on how many features it has. That is why the
> numbers below come with their sample sizes, and why some things are reported
> as *not measured*.

<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

## Contents

1. [What you can do](#1-what-you-can-do)
2. [Quick start](#2-quick-start)
3. [How it works](#3-how-it-works)
4. [Project layout](#4-project-layout)
5. [Configuration](#5-configuration)
6. [API](#6-api)
7. [Tests and evaluation](#7-tests-and-evaluation)
8. [Development corpora](#8-development-corpora)
9. [Known limitations](#9-known-limitations)
10. [Team and documentation](#10-team-and-documentation)

<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

## 1. What you can do

| Page | What it does |
|---|---|
| **Sign up / profile** (`register.html`, `complete-profile.html`) | You create an account and answer a short profile: state, age group, occupation, education and income band. The assistant uses it to tailor answers. |
| **Home** (`user_home.html`) | Your starting point after you sign in. |
| **Explore** (`explore.html`) | Shows only your documents. You can search titles or the passages inside every document. Each result gives its page, and the counters show documents and pages. |
| **Document** (`document.html`) | Three tabs: **Read** (the pages as paragraphs), **Sections** (detected clauses, each with *See it on the page*) and **Key facts** (dates, amounts, authorities and obligations). Buttons let you ask about the document, explain it in simple words, open the original PDF, or save it. |
| **Ask** (`chat.html`) | The chat assistant, covered in detail below. |
| **What changed** (`updates.html`) | Compares an older and a newer issue of one policy, covered in detail below. |
| **My Profile** (`persona.html`) | What the assistant remembers about you (only what you confirm), and rule-based eligibility with each condition quoted from its source. |
| **Policy Watch** (`watch.html`) | Follow a policy. When a new issue arrives, a seven-step agent workflow reads it, compares it, checks every change and alerts followers inside the app. |
| **Add document** (`add-document.html`) | Upload a PDF. To make two uploads comparable, give the second issue the same *document group*. |
| **Saved** (`saved.html`) | Passages you have bookmarked. |

### Ask, in detail

- **It knows who it is talking to.** Say "hi" and it greets you from your
  profile ("I see you're a farmer from Rajasthan, aged 18–25…"). Ask *"which
  schemes suit me?"* and you get scheme cards for your occupation. Each card has
  **Open official PDF ↗** and **Add to my documents**, and the second button
  imports the PDF straight into your library.
- **Your documents come first.** Retrieval is hybrid: BM25 and dense embeddings
  combined with Reciprocal Rank Fusion. A sufficiency check runs before any
  answer is written, so a question the documents can't answer is declined rather
  than guessed.
- **Outside sources come next, and are labelled.** When your documents don't
  cover a question, Ask can read a short list of **official** scheme PDFs. Their
  hosts are on an allowlist and they are fetched over HTTPS only. Examples are
  PM-KISAN, PMFBY, the RBI KCC circular, PM-SYM, Mudra, PMJDY and PIB
  backgrounders.
- **Wikipedia is used for background only.** It is labelled *not an official
  source* and is never used to decide whether you are eligible for anything.
- **Each external citation shows its URL, publisher, "as of" date and the date
  it was fetched.**
- **Your personal data stays local.** Only topic words are sent to outside
  services, never your name, contact details, age or income.
- **Citations are checked.** Every `[S1]` marker must match text that is
  actually stored for that clause. A citation the model invented is removed and
  reported. Clicking a marker opens the passage in the document view.
- **It works without a language model.** If no model is configured, the answer
  is assembled word for word from the matching passages and labelled
  *extractive*. It is never presented as model-written.

### Persona memory, change table and Policy Watch

See [`backend/docs/PERSONA_CHANGE_TABLE_POLICY_WATCH.md`](backend/docs/PERSONA_CHANGE_TABLE_POLICY_WATCH.md),
which includes the demo script and the limitations.

- **Eligibility is decided by rules, not by the model.**
- **"What changed, at a glance"** is a table of before and after, each row
  checked against its page.
- **Policy Watch** is a fixed agent workflow. Only its summary step uses a model.

### Policy impact: what a change means for you

For every verified change between two versions, BodhSetu works out whom it
concerns, what kind of change it is, the conditions and dates it sets, and the
quoted clause and page behind each. Your profile is then matched to it by fixed
rules: **applies to you**, **may apply (check)**, **not shown to apply to your
profile**, or **not enough evidence**, with the reason and the details still
missing. The AI model only explains those verdicts, and its draft is checked
before you see it. It appears on What changed, the Briefing, Ask ("how does this
affect me?"), Policy Watch alerts and My profile. Details, rules, measurements
and limits: [`backend/docs/POLICY_IMPACT.md`](backend/docs/POLICY_IMPACT.md).

### One chat, several agents

The Ask page now talks to `POST /api/agent/ask`. One message can ask several
things ("Am I eligible for this scheme, what documents do I need, and what
changed in the latest version?"). An intent step routes it, mostly by rules;
then only the needed agents run: retrieval, eligibility (rules, never the
model), comparison (the verified change table), guidance (quoted documents,
steps and deadlines) and an independent citation check. The page shows each
step as it really runs. A greeting or single question costs no extra model
call. Details and limits:
[`backend/docs/AGENT_ORCHESTRATION.md`](backend/docs/AGENT_ORCHESTRATION.md).

A clean database for testing freshly uploaded PDFs:
`python -m backend.scripts.knowledge_base create --name niyamsetu_hackathon`
(and `reset --db NAME`, a dry run unless `--confirm NAME` is given).

### What changed, in detail

- **A verdict at the top.** One plain-language sentence, such as *"Mostly the
  same, with targeted changes"* or *"Substantially revised"*. Under it, a colour
  bar shows how much was unchanged, reworded, new and taken out.
- **Tabs:** Reworded · New · Taken out · Unchanged · Everything.
- **True side-by-side rows.** Removed words are struck through on the left and
  new words are highlighted on the right.
- **Noise is hidden by default.** This covers headings, contents lists and
  spacing artefacts from the PDF (`majori ty` → `majority`). A passage where a
  number changed is never hidden.
- **Matches the matcher is unsure of are flagged** with a *check this match*
  badge.
- **Every row links back to its page,** marked *✓ checked against the page*.

### Accounts and privacy

Each account sees its own documents plus shared, ownerless ones, and **never
another account's**. This rule (`backend/app/api/visibility.py`) applies to
listing, search, facets, document pages, Ask retrieval and Compare. Asking for
another account's document returns `404`.

---

## 2. Quick start

**You need:** Windows, Python 3.11, PostgreSQL 14+ (18.6 is what we use).
<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

```bat
:: 1. environment
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt

:: 2. configuration: then edit .env and set NIYAMSETU_DB_PASSWORD
copy .env.example .env

:: 3. an empty database for the app
"C:\Program Files\PostgreSQL\18\bin\createdb" -U postgres niyamsetu_app

:: 4. run
start.bat
```text
┌──────────────────────────────────────┐
│ BodhSetu                             │
│                                      │
│ 🔍 Search government policies...     │
│                                      │
│ [Upload Document]                    │
│                                      │
│ Recent Updates                       │
│                                      │
│ 🔴 New Policy        🟡 Amended      │
│ 🟢 Scheme Update     🔵 Notification │
└──────────────────────────────────────┘
```

Optional, once: semantic search and reranking need the extra packages in
`rag_module/requirements.txt` and, for reranking, the model (about 92 MB).
Without them Ask runs on keyword search.

```bat
.venv\Scripts\python -m pip install -r rag_module\requirements.txt
```

```bat
.venv\Scripts\python -c "from huggingface_hub import snapshot_download as d; d('cross-encoder/ms-marco-MiniLM-L-6-v2', revision='233902d25c440f23af6f7d6e94d2946bac0bee0a', allow_patterns=['model.safetensors','*.json','vocab.txt'])"
```

`start.bat` checks the virtualenv, `.env`, PostgreSQL, the migrations and the
port, then opens the browser. Each check that fails names its own cause.
`start.bat 8080` uses another port. One FastAPI process serves **both** the API
and the frontend, so there is no second server and no CORS to set up.

| | |
|---|---|
| BodhSetu | http://127.0.0.1:8000/ |
| Ask | http://127.0.0.1:8000/chat.html |
| Explore | http://127.0.0.1:8000/explore.html |
| What changed | http://127.0.0.1:8000/updates.html |
| Add a document | http://127.0.0.1:8000/add-document.html |
| API docs (Swagger) | http://127.0.0.1:8000/docs |

To start by hand instead of with `start.bat`:

```bat
.venv\Scripts\python -m backend.app.db.migrate
.venv\Scripts\python -m uvicorn backend.app.api.main:app --reload
```

The app starts on **`niyamsetu_app`**, which is empty at first. Sign up, then
either upload a PDF or ask *"which schemes suit me?"* and add one from the cards.

<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

## 3. How it works

```mermaid
flowchart LR
    PDF["Official PDF"] --> V["Validate<br/>type · size · SHA-256"]
    V --> X["Extract per page<br/>raw text kept verbatim"]
    X --> N["Normalise + remove<br/>running headers (reversible)"]
    N --> S["Segment<br/>paragraph AND clause-aware"]
    S --> DB[("PostgreSQL<br/>documents · versions · pages<br/>segments · segment_pages")]

    DB --> API["FastAPI /api"]
    API --> EX["Explore + Search<br/>PostgreSQL full-text"]
    API --> CMP["Compare<br/>clause alignment + word diff"]
    API --> ASK["Ask<br/>BM25 + dense → RRF<br/>→ sufficiency gate → LLM<br/>→ citation verifier"]
    EXT["Official scheme PDFs<br/>+ Wikipedia (background)"] -.-> ASK
    EX & CMP & ASK --> UI["BodhSetu frontend"]
```

| Stage | Where | Key idea |
|---|---|---|
| Extraction | `backend/app/document_processing/pdf_extractor.py` | `pypdf`, one record per page. `raw_text` is never overwritten. |
| Cleaning | `document_processing/page_cleaning.py` | A line repeated on ≥90% of pages is a running header. It is removed reversibly, and each removal is recorded with its evidence. |
| Segmentation | `document_processing/segmentation.py` | Two methods stored side by side: a **paragraph** baseline and **clause-aware**, which detects `3.2`, `(iv)`, `(a)`, annexures and headings. A clause can cross a page break. |
| Provenance | `segments` + `segment_pages` | Every clause has `page_start`/`page_end` plus per-page character offsets into `normalized_text`. All 501 clauses in the development corpus rebuild exactly from those offsets. |
| Storage | `backend/app/db/` | SQLAlchemy Core with plain SQL migrations. A runner guards each applied migration's SHA-256, and each version is loaded in one transaction. |
| Search | `backend/app/library_search/` | `ts_rank_cd` over a stored `tsvector` with a GIN index, plus `ts_headline` snippets, facets and suggestions. |
| Compare | `backend/app/comparison/` | Four-stage clause alignment (clause number, exact text, TF-IDF cosine, leftovers), change classification, a word-level diff and rule-based entities. |
| Ask | `backend/app/ask/` + `rag_module/` | Covered in detail below. |

The Ask stage in more detail:

- **Conversation routing.** Greetings and "which schemes suit me?" are answered
  by `conversation.py` with no retrieval or LLM call.
- **Search chunks.** Small clauses are merged and huge ones split for search
  (`chunking.py`). Each citation still names one stored clause.
- **Chat memory.** A follow-up carries the earlier question into the search
  (`followup.py`).
- **Spelling and Hinglish.** Handled by rules (`query_normalize.py`).
- **Retrieval.** Hybrid BM25 + dense, fused with RRF. The index is built at
  server start and passage vectors are cached.
- **Reranker.** A small cross-encoder reorders the best 20 candidates
  (`reranking/`). It adds about 0.7 s on a CPU, and `NIYAMSETU_RAG_RERANK=off`
  turns it off. It needs the model in the local Hugging Face cache; without it
  Ask runs without reranking.
- **Figure check.** A sentence stating a number that is not in the sources
  is removed (`citation/grounding.py`).
- **Personalisation.** A topic-less question is expanded with your occupation's
  terms (`personalization.py`).
- **External discovery.** Lives in `rag_module/external/`.
- **Generation.** Uses Groq, or any OpenAI-compatible endpoint, over `httpx`.
- **Citation verification.** Every citation must be a verbatim match.

<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

## 4. Project layout

```text
NiyamSetu/
├── start.bat                  one-click launcher
├── requirements.txt           pinned dependencies (root: shared by backend, evaluation, data scripts)
├── pytest.ini                 runs backend/tests and rag_module/tests
├── .env.example               configuration template (.env is git-ignored)
│
├── frontend/                  BodhSetu: plain HTML/CSS/JS, served by FastAPI at /
│   ├── index · login · register · complete-profile · user_home
│   ├── explore · document · chat · updates · saved · add-document
│   └── assets/api.js          shared fetch + label helpers
│
├── backend/
│   ├── app/
│   │   ├── api/               FastAPI app, documents API, auth, visibility, ingestion
│   │   ├── db/                engine, migrations, loader, read queries
│   │   ├── document_processing/   extraction, cleaning, segmentation, CLIs
│   │   ├── library_search/    full-text search + facets
│   │   ├── comparison/        Compare: alignment, diff, entities, change table
│   │   ├── persona/           confirmed facts and rule-based eligibility
│   │   ├── watch/             the Policy Watch agent workflow
│   │   └── ask/               Ask API, conversation routing, corpus loading
│   ├── docs/                  all design docs and reports
│   ├── scripts/               hand-run helpers (corpus setup, export, browser opener)
│   └── tests/
│
├── rag_module/                retrieval, generation, citation checking, personalisation
│   ├── retrieval/             BM25, dense, hybrid (RRF)
│   ├── generation/            prompt, context blocks, LLM providers
│   ├── citation/              citation verifier
│   ├── external/              official-source registry, safe fetcher, Wikipedia
│   ├── personalization.py
│   └── pipeline.py            the Ask pipeline end to end
│
├── data/                      manifests, provenance, annotations (PDFs are git-ignored)
├── evaluation/                experiment scripts and dated reports
│
└── search_preview/ · compare_preview/ · preview_app/
                               throwaway developer UIs, not the product
```

<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

## 5. Configuration

Settings live in `.env`. It is git-ignored, and `.env.example` documents every
setting.

| Setting | Purpose |
|---|---|
| `NIYAMSETU_DB_HOST` / `PORT` / `NAME` / `USER` / `PASSWORD` | Database connection. Set `NIYAMSETU_DB_NAME=niyamsetu_app` for the app. |
| `NIYAMSETU_TEST_DATABASE_URL` | A throwaway database for the integration tests. Its name **must** contain `test`. |
| `NIYAMSETU_RAG_LLM_PROVIDER` / `MODEL` / `API_KEY` | Answer generation. We use `groq` with `openai/gpt-oss-120b`. Leave unset for extractive answers only. |
| `NIYAMSETU_RAG_LLM_MAX_TOKENS` | Use `2500` for gpt-oss: it spends tokens on reasoning before it answers. |
| `NIYAMSETU_RAG_ENABLE_DENSE` | `0` keeps retrieval lexical-only and skips loading the embedding model. |
| `NIYAMSETU_RAG_WARMUP` · `NIYAMSETU_RAG_CHUNKING` · `NIYAMSETU_RAG_EMBED_CACHE` | `0` turns off the startup index build, search chunks, or the vector cache. |
| `NIYAMSETU_EXTERNAL_SOURCES` | `0` keeps Ask strictly inside your own documents. |
| `NIYAMSETU_EXTERNAL_CONTACT` | A contact address for the User-Agent header. Wikipedia rejects anonymous clients, so without this Ask skips Wikipedia and says so. |
| `NIYAMSETU_WATCH_INTERVAL_HOURS` | How often to check followed official sources. `0` (default) means only when asked. |
| `NIYAMSETU_SERVE_FRONTEND` | `0` gives an API-only server. |

> **Changing the model?** First check it is available on your account. A model
> your key can't use returns **404, not 401**. `GET /api/ask/status` shows what
> is configured, but never the key.

<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

## 6. API
### 🏆 The main idea in one sentence

> **BodhSetu is an NLP-powered platform that turns complicated government documents into simple, searchable, multilingual and actionable information while detecting what changed between policies.**

All routes are under `/api`, JSON only. Identifiers are public ids (`DOC-0001`,
`VER-0001`, `CLS-0000123`), never database integers. Errors use one envelope:
`{"error": {"code", "message", "details"}}`.

| Area | Routes |
|---|---|
| Health | `GET /health` |
| Accounts | `POST /check-user` · `POST /register` · `POST /login` · `POST /logout` · `GET /me` |
| Documents | `POST /documents/ingest` · `GET /documents` · `GET /documents/{id}` · `GET /documents/{id}/pages` · `GET /documents/{id}/clauses` · `DELETE /documents/{id}` |
| Search | `GET /search` · `GET /search/clauses` · `GET /search/suggest` · `GET /library/facets` |
| Compare | `GET /compare/options` · `POST /compare` · `GET /compare/entities` · `GET /compare/entities/labels` |
| Ask | `POST /ask` · `GET /ask/status` · `POST /ask/sources/{source_id}/import` |
| Persona | `GET/POST/DELETE /me/facts` · `DELETE /me/facts/{key}` · `GET /me/eligibility` |
| Change table | `POST /compare/table` |
| Policy Watch | `GET /watch` · `POST /watch/follow` · `DELETE /watch/follow/{id}` · `POST /watch/{id}/new-issue` · `POST /watch/{id}/check` · `GET /watch/runs/{run_id}` · `POST /watch/alerts/{id}/read` |

Every citation in the system has the same shape. `quote` is always a verbatim
substring of the clause:

```json
{ "document_id": "DOC-0001", "version_id": "VER-0001", "clause_id": "CLS-0000123",
  "page_start": 3, "page_end": 3, "quote": "…" }
```

Full reference: [`backend/docs/api.md`](backend/docs/api.md) and Swagger at `/docs`.

<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

## 7. Tests and evaluation
# Running BodhSetu

## Start it — one click

```bat
.venv\Scripts\python -m pytest                       :: everything
.venv\Scripts\python -m pytest -m "not integration"  :: no PostgreSQL needed
.venv\Scripts\python -m evaluation.data_quality      :: 13 data-quality checks
```

**Current run (2026-11-30): 1,809 passed, 0 failed.** This includes the
integration tests against `niyamsetu_test`.

The measured results below are **diagnostics, not validated benchmarks**. Each
was judged by a single annotator who is not independent of the system, and
inter-annotator agreement is **pending**.

| What | Result | Sample |
|---|---|---|
| Extractor choice (Exp. A) | Keep `pypdf`. PyMuPDF only *hides* the Devanagari loss. | 4 documents, 5 conditions |
| Segmentation boundary F1 (Exp. B) | Paragraph **0.865**, clause-aware **0.714**. Clause-number recovery 0% vs **92.9%**. | 21 clauses, 4 pages |
| Page provenance | **501 / 501** clauses rebuild from their stored offsets | full development corpus |
| Search P@5 | Full-text **0.84** vs substring **0.34** | 20 queries |
| Ask retrieval Recall@10 (older benchmark, raw clauses) | Hybrid **1.000** (BM25 0.895, dense 0.895). MRR 0.787. | 19 questions |
| Ask: right evidence reaches the model | **0.60 → 0.90** after Phase 1 and a reranker (held-out 0.64 → 0.95) | 60 answerable questions |
| Ask: generated answers | 22 of 29 had the gold facts, 7 declined, **0 answered without them**. 12 / 12 unanswerable declined. | 41 questions, not a random sample |
| Compare citations | **5,104 / 5,104** resolve to their page offsets | 12 real RBI version pairs |
| Entity extraction (rule-based) | Span F1 **0.61** exact / **0.69** relaxed. AUTHORITY recall 0.22. | 30 clauses, 90 mentions |

**Not measured:**

- **Answer quality before Phase 1,** so there is no before/after figure for
  hallucination.
- **Compare alignment accuracy.** No clause-level annotation exists yet (D-13).
- **Extraction character and word error rates (CER/WER).**
- **Cleaning correctness.**

The scorers for these exist and report `PENDING`. A test keeps any invented
number out.

Ask in detail, including what got worse: [`evaluation/ask-eval-phase1.md`](evaluation/ask-eval-phase1.md).
Run it with `python -m evaluation.ask_eval --label my-run` (add `--generate` to
score model answers; this uses your API quota).

Every metric with its method: [`backend/docs/final-backend-evaluation.md`](backend/docs/final-backend-evaluation.md).

<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

## 8. Development corpora

The app uses `niyamsetu_app`. Three other databases hold the evaluation corpora.
Each is one `.env` line away (`NIYAMSETU_DB_NAME=…`), and the app never writes to
them.

| Database | Contents | Used for |
|---|---|---|
| `niyamsetu` | 4 RBI PDFs, 57 pages, 501 segments | Every extraction and segmentation number |
| `niyamsetu_sample` | 17 documents from RBI, IRDAI and NABARD | Search evaluation |
| `niyamsetu_compare` | 9 RBI master-circular issues (3 circulars × 3 years), 12 version pairs | Compare |

These databases are rebuilt from official sources with SHA-256 provenance. The
PDFs themselves are not committed.

```bat
:: 4-document development corpus
.venv\Scripts\python -m backend.app.document_processing.cli --manifest data/manifest.csv
.venv\Scripts\python -m backend.app.document_processing.segmentation_cli --all
.venv\Scripts\python -m backend.app.db.loader

:: search corpus
.venv\Scripts\python data\sample_corpus\fetch_sample_corpus.py
.venv\Scripts\python -m backend.app.document_processing.cli --manifest data\sample_corpus\manifest.csv --output-dir data\sample_corpus\processed
.venv\Scripts\python -m backend.app.document_processing.segmentation_cli --all --processed-dir data\sample_corpus\processed
.venv\Scripts\python -m backend.scripts.setup_sample_database

:: version-pair corpus
.venv\Scripts\python data\version_pairs\fetch_version_pairs.py
.venv\Scripts\python data\version_pairs\fetch_version_pairs.py --verify
.venv\Scripts\python -m backend.app.document_processing.cli --manifest data\version_pairs\manifest.csv --output-dir data\version_pairs\processed --verify-checksums
.venv\Scripts\python -m backend.app.document_processing.segmentation_cli --all --processed-dir data\version_pairs\processed
.venv\Scripts\python -m backend.scripts.setup_compare_database
```

Where the version-pair documents come from, and how each one names its
predecessor: [`data/version_pairs/README.md`](data/version_pairs/README.md).

---

## 9. Known limitations

- **Small corpus.** Most documents are from RBI. The results do not generalise to
  government documents in general (D-10).
- **English only.** Devanagari text in bilingual PDFs comes out corrupted, and no
  available extractor fixes it. Hindi and Punjabi output are **out of scope for
  now** (D-3).
- **No OCR.** Scanned PDFs are excluded.
- **Tables are flattened into text.** Compare can report table rows that moved as
  policy changes (D-12, the clearest next improvement).
- **Clause-aware segmentation is rule-based** and tuned to the numbering styles
  we have seen.
- **Compare is greedy and lexical.** A clause reworded without shared vocabulary
  will not be matched.
- **The official-source list is hand-curated and short.** Occupations such as
  salaried and retired have only a few entries. myScheme and data.gov.in are not
  integrated yet.
- **Accounts are still prototype-grade.** Passwords use salted scrypt, only a
  fingerprint of each session token is stored, and sign-in, sign-up and account
  lookups are rate limited. Still missing: password reset and email or phone
  verification. The account check still reveals whether an email or number is
  registered (only more slowly now). The limits are held in memory, so they reset
  on restart, assume one server process, and behind a proxy would treat every
  visitor as one address. A public deployment also needs HTTPS.
- **After upgrading an older database,** run
  `python -m backend.scripts.upgrade_password_hashes --apply` (back up first),
  then restart the server. It protects old password hashes and session tokens
  without changing passwords or signing anyone out.
- **Evaluation uses one annotator throughout.** See §7.

---

## 10. Team and documentation

| # | Role | Owns |
|---|---|---|
| 1 | Backend + document NLP | Ingestion, schema, API, extraction and segmentation experiments, data quality |
| 2 | Frontend + classification | BodhSetu UI, TF-IDF vs Transformer classification *(planned)* |
| 3 | Ask | Retrieval (BM25 / dense / hybrid), RAG, citation correctness |
| 4 | Compare | Clause alignment, change classification, entity extraction |
| 5 | Library intelligence + integration | Search and its evaluation, integration tests, end-to-end report |

**Status:** ingestion, storage, the API, Explore and Search, the document view,
Compare, Ask and the integrated frontend are all built. **Document
classification is the last module not yet implemented.**

| Read this | For |
|---|---|
| [`backend/docs/PROJECT_STRUCTURE_AND_MODULE_GUIDE.md`](backend/docs/PROJECT_STRUCTURE_AND_MODULE_GUIDE.md) | **Start here.** What exists and where it lives. |
| [`backend/docs/backend-integration-contract.md`](backend/docs/backend-integration-contract.md) | IDs, schemas, provenance rules, error codes |
| [`backend/docs/RAG_IMPLEMENTATION_AND_INTEGRATION_REPORT.md`](backend/docs/RAG_IMPLEMENTATION_AND_INTEGRATION_REPORT.md) | Ask: design, defects found, measurements |
| [`backend/docs/COMPARISON_IMPLEMENTATION_REPORT.md`](backend/docs/COMPARISON_IMPLEMENTATION_REPORT.md) | Compare: alignment, evidence, what is not measured |
| [`backend/docs/LIBRARY_SEARCH_IMPLEMENTATION_REPORT.md`](backend/docs/LIBRARY_SEARCH_IMPLEMENTATION_REPORT.md) | Search: design and measured results |
| [`backend/docs/FINAL_FRONTEND_BACKEND_INTEGRATION_REPORT.md`](backend/docs/FINAL_FRONTEND_BACKEND_INTEGRATION_REPORT.md) | How the frontend is served and wired to the backend |
| [`backend/docs/phase3-postgresql.md`](backend/docs/phase3-postgresql.md) | Schema design, with viva Q&A |
| [`backend/docs/pdf-extraction.md`](backend/docs/pdf-extraction.md) · [`phase2-segmentation.md`](backend/docs/phase2-segmentation.md) | The extraction and segmentation pipeline |
| [`backend/docs/final-backend-evaluation.md`](backend/docs/final-backend-evaluation.md) | Every metric, with sample sizes |
| [`CLAUDE.md`](CLAUDE.md) | Full project reference and open decisions (D-1 … D-13) |

---

*Where it could go next:* Hindi and Punjabi explanations, myScheme integration,
table-aware segmentation, an annotated version pair for real Compare accuracy,
and automatic monitoring of new notifications.
| [`backend/docs/PROJECT_STRUCTURE_AND_MODULE_GUIDE.md`](backend/docs/PROJECT_STRUCTURE_AND_MODULE_GUIDE.md) | **Read first.** What exists, where it lives, where your module goes |
| [`backend/docs/BACKEND_FINAL_COMPLETION_REPORT.md`](backend/docs/BACKEND_FINAL_COMPLETION_REPORT.md) | What is built and what was verified, with the honest gaps |
| [`backend/docs/backend-integration-contract.md`](backend/docs/backend-integration-contract.md) | **Start here if you are integrating.** IDs, schemas, provenance rules, errors |
| [`backend/docs/api.md`](backend/docs/api.md) | Endpoints, examples, ingestion flow |
| [`backend/docs/phase3-postgresql.md`](backend/docs/phase3-postgresql.md) | Schema design, every decision with a viva Q&A |
| [`backend/docs/final-backend-evaluation.md`](backend/docs/final-backend-evaluation.md) | **Every metric**, with sample sizes and limitations |
| [`backend/docs/evaluation-audit.md`](backend/docs/evaluation-audit.md) | What is measured, what is not, what is pending |
| [`backend/docs/pdf-extraction.md`](backend/docs/pdf-extraction.md), [`backend/docs/phase2-segmentation.md`](backend/docs/phase2-segmentation.md) | Pipeline design and findings |
| [`backend/docs/LIBRARY_SEARCH_IMPLEMENTATION_REPORT.md`](backend/docs/LIBRARY_SEARCH_IMPLEMENTATION_REPORT.md) | **Library & Search**: what was built, measured results, defects, limitations |
| [`backend/app/library_search/README.md`](backend/app/library_search/README.md) | Search endpoint reference and the reuse map |
| [`backend/docs/COMPARISON_IMPLEMENTATION_REPORT.md`](backend/docs/COMPARISON_IMPLEMENTATION_REPORT.md) | **Compare**: the teammate-module audit, the integration, every measured number, and what is deliberately *not* measured |
| [`backend/app/comparison/README.md`](backend/app/comparison/README.md) | Compare module reference: the four-stage matcher, evidence, why no table |
| [`data/version_pairs/README.md`](data/version_pairs/README.md) | The genuine RBI version-pair corpus and its provenance |
| [`data/annotations/entities/README.md`](data/annotations/entities/README.md) | The entity annotation guideline, written before the annotations |
| [`CLAUDE.md`](CLAUDE.md) | Project reference and open decisions |

## 11. Known limitations

Honest and load-bearing — see `backend/docs/final-backend-evaluation.md` §9 for the full list.

- **The verified development corpus is 4 documents, one authority (RBI), zero
  scanned** (D-10). Nothing here generalises to government documents at large.
  Two further corpora exist in separate databases — 17 documents / 3
  authorities for search, and 9 documents / 3 genuine version chains for
  Compare — but all 9 of the version-pair documents are also RBI, so D-10 is
  advanced rather than closed.
- **Compare has no alignment accuracy figure, deliberately.** No clause-level
  annotation exists for the 288 pages of master circulars, so the evaluation
  reports invariants (12/12 version pairs pass), a self-comparison check (929
  clauses against themselves: 100% unchanged) and descriptive counts — never a
  score. Annotating one real pair is the highest-value next step.
- **Entity extraction: only the rule-based condition was measured.** Exact
  span F1 **0.61** / relaxed **0.69** on 30 clauses and 90 mentions judged by
  one non-independent annotator. `AUTHORITY` recall is **0.22** — a closed list
  of patterns cannot find the individual bank names in a district annexure,
  which is the measured argument for a statistical model. CRF and transformer
  conditions were **not run**, with the reasons recorded and pinned by tests.
- **No independent validation of segmentation.** Boundary F1 comes from 21
  clauses annotated by one non-independent annotator; inter-annotator agreement
  is **PENDING**.
- **Cleaning correctness is unmeasured.** Removals are reversible and audited,
  which makes a mistake recoverable — not absent.
- **Extraction has no accuracy figure** (no ground-truth transcription).
- **Devanagari text is corrupted** and no available extractor fixes it.
- **Tables flatten**; up to 39.9% of clause-aware segments overlap a detected
  table region (an upper bound, not a false-positive rate).
- **No authentication.** Anyone who can reach the port can ingest.

<p align="center"><img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/></p>

<div align="center">


## 👥 Group Members

<p align="center">
  <img src="https://readme-typing-svg.demolab.com?font=Fira+Code&weight=600&size=18&duration=3000&pause=800&color=A78BFA&center=true&vCenter=true&width=500&lines=Team+BodhSetu;Built+together" alt="Team typing animation"/>
</p>

<br/>

<a href="https://github.com/Rohit-lpu-ai">
  <img src="https://img.shields.io/badge/Rohit%20Sharma-38bdf8?style=for-the-badge&logo=github&logoColor=white" alt="Rohit Sharma"/>
</a>
<a href="https://github.com/Diw696">
  <img src="https://img.shields.io/badge/Diwarka%20Kaushik-a78bfa?style=for-the-badge&logo=github&logoColor=white" alt="Diwarka Kaushik"/>
</a>
<a href="https://github.com/Shivambharti28">
  <img src="https://img.shields.io/badge/Shivam%20Bharti-34d399?style=for-the-badge&logo=github&logoColor=white" alt="Shivam Bharti"/>
</a>
<a href="https://github.com/Rajat6125">
  <img src="https://img.shields.io/badge/Rajat-f59e0b?style=for-the-badge&logo=github&logoColor=white" alt="Rajat"/>
</a>
<a href="https://github.com/mechapaia">
  <img src="https://img.shields.io/badge/Mechapaia-f43f5e?style=for-the-badge&logo=github&logoColor=white" alt="Mechapaia"/>
</a>
<br/>

| Rohit Sharma | Diwarka Kaushik | Shivam Bharti | Rajat | Mechapaia |
|:---:|:---:|:---:|:---:|:---:|
| 🧑‍💻 | 🧑‍💻 | 🧑‍💻 | 🧑‍💻 | 🧑‍💻 |


<p align="center">
  
  <strong>🌟 Shared Vision. Collective Effort. Lasting Impact.</strong>
</p>

<p align="center">
  <img src="https://capsule-render.vercel.app/api?type=rect&color=gradient&customColorList=6,11,20&height=3" width="100%" alt=""/>
</p>
<div align="center">
  <img src="https://capsule-render.vercel.app/api?type=waving&color=gradient&customColorList=6,11,20&height=100&section=footer" width="100%" alt=""/>
</div>
