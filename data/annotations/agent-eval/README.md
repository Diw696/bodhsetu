# Agent evaluation sets

Questions for `evaluation/agent_eval.py`, which runs them through
`POST /api/agent/ask` on a separate database and scores each measure on its own.

| File | Written by | Independent? | Items |
|---|---|---|---|
| `builder_set.jsonl` | the person who built the agent layer (2026-11-30) | **No** | 36 |
| `independent_set.jsonl` | *not yet written* — a teammate who has not read the agent code | Yes, once it exists | target 30+ |

**Numbers from `builder_set.jsonl` are a regression check, not an accuracy
claim.** The same person wrote the routing rules and the questions, so the
questions naturally use phrasings the rules handle. Quote accuracy only from an
independent set.

## How to write the independent set (about an hour)

1. Do **not** read `backend/app/agents/intent.py` first.
2. Read the uploaded corpus (`CORPUS` in `evaluation/agent_eval.py`): the AICTE
   internship policy, the RBI minority-communities circular (2018 and 2019 issues)
   and the PM-USP guidelines for account A; the KCC backgrounder and PM-KISAN
   guidelines for account B.
3. Write questions the way a student or farmer would actually type them, in
   English and in Hinglish. Aim for a mix: about 10 plain questions, 6 asking
   about eligibility, 6 about documents or how to apply, 4 about what changed, 4
   that no document answers, and some that combine two or three of these.
4. For each, fill in one line of JSON with the fields below. Look the answer up
   in the PDF yourself; write `answer_contains` from the PDF's own wording.
5. Save as `independent_set.jsonl` and run:
   `python -m evaluation.agent_eval --db niyamsetu_hackathon --set data/annotations/agent-eval/independent_set.jsonl --label independent --out evaluation/agent-eval/independent_<date>.json`

## Fields

| Field | Meaning |
|---|---|
| `id` | unique, e.g. `i01` |
| `who` | `A` (student account) or `B` (farmer account) |
| `question` | exactly what the user types |
| `history` | earlier questions in the same chat, oldest first (for follow-ups) |
| `context` | corpus group the chat was last about (`aicte`, `rbi-minority`, `pmusp`, `kcc`, `pmkisan`) or `null` |
| `scope` | group if the chat was opened from that document's page, else `null` |
| `expected_intents` | any of `question`, `eligibility`, `guidance`, `compare`, `updates`, `scheme_discovery`, `memory`, `conversation` |
| `expected_tools` | tools that must run, e.g. `["compare_policy_versions"]`; `[]` if you do not care |
| `expected_document` | group the answer must come from, or `null` |
| `expect` | `answer`, `refuse`, `clarify`, `compare` or `any` |
| `answer_contains` | phrases from the PDF; any one present counts (a lenient proxy, not a human judgement) |
| `expected_eligibility` | `not_eligible`, `needs_info` or `meets_checked`, decided by reading the scheme's conditions yourself |
| `language` | `en` or `hinglish` |

`template.jsonl` has one example line of each kind.
