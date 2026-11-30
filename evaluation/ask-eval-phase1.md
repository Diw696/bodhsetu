# Ask, Phase 1: measured before and after

Run 2026-11-30. Script: `evaluation/ask_eval.py`. Questions and their
limitations: `data/annotations/ask-eval/README.md`. Raw results, including every
generated answer: `evaluation/ask-eval/*.json`.

**Read the limitations first:** 72 questions, 9 documents, one annotator who
also built the system. These are diagnostics, not a validated benchmark.

## Retrieval: does the right evidence reach the model?

`answer ready` = the question was accepted **and** all gold evidence is inside
the 7,000-character context. Hybrid retrieval unless stated.

| Run | answer ready | held-out only | MRR | unanswerable refused by the gate |
|---|---|---|---|---|
| Before, keyword only (the first ~60 s after every start) | 0.32 | 0.45 | 0.30 | 0.75 |
| **Before** | **0.60** | 0.64 | 0.53 | 0.50 |
| + retrieval chunks | 0.77 | 0.86 | 0.64 | 0.33 |
| + chat memory | 0.83 | 0.91 | 0.69 | 0.33 |
| **+ spelling and Hinglish (after)** | **0.85** | 0.86 | 0.76 | 0.33 |

By category, before → after: direct 0.75 → 0.95 · paraphrase 0.75 → 0.81 ·
scenario 0.50 → 1.00 · follow-up 0.25 → 0.75 · Hinglish 0.33 → 0.83 ·
typo 0.50 → 0.50.

Two results went the wrong way and are not hidden:

- **The gate refuses fewer unanswerable questions (0.50 → 0.33).** Bigger chunks
  share more words with any question. The model is now the main safeguard here
  (next section).
- **The last step lowered held-out answer-ready from 0.91 to 0.86** (one
  question) while raising dev, MRR and evidence-in-context. It was not
  inspected, to keep the held-out set clean. Typos ended where they began.

## Generated answers (`openai/gpt-oss-120b`, temperature 0)

Two runs, because the first sample turned out to be easy.

**Fixed sample:** all 12 unanswerable plus every third answerable question.

| | Result |
|---|---|
| Answerable, answer contains the gold facts | 20 / 20 |
| Unanswerable, correctly declined (by gate or model) | 12 / 12 |

All 32 answers were also read by hand and agreed with the string check. But
19 of the 20 answerable questions were ones retrieval already handled, so
**20/20 overstates the system.**

**The hard cases:** all 9 answerable questions where retrieval did *not* deliver
the evidence.

| | Result |
|---|---|
| Declined | 7 / 9 |
| Answered with the gold facts | 2 / 9 |
| Answered without them (a likely wrong answer) | **0 / 9** |

Reading the two together: over the 41 model runs, no answer that was given
lacked its gold facts and no unanswerable question was answered. When retrieval
fails, this system mostly says it does not know. That is the safe failure, and
it is also the next thing to fix.

**Not measured:** answer quality *before* Phase 1, so no claim is made that
hallucination went down. Extra claims beside a correct fact are not checked.

## The figure check

A sentence stating a number that is not in the sources is removed. In these runs
it fired once, and it was a **false alarm**: the source printed `31.3.2020` and
the check read `31.3` as a decimal. Fixed, with a test. The runs above were made
before the fix, which can only have removed text from one declined answer. The
check has not yet been seen to catch a real invented figure in a live run; its
unit tests cover that case.

## Startup

| | Semantic search ready after |
|---|---|
| Before (every start) | 62–120 s |
| After, first start | ~30–70 s, begins when the server starts |
| After, later starts | **8–9 s** (passage vectors cached) |

On the application database, the 8 questions probed before this work (3 refused
during warm-up, and a follow-up that retrieved unrelated documents) were all
accepted with the right document ranked first. That checks retrieval only.

## Reranker (added later the same day)

`cross-encoder/ms-marco-MiniLM-L-6-v2`, revision `233902d2`, Apache-2.0, about
92 MB, run on the CPU. It reorders the best 20 candidates. Two modes were
compared; **"replace" was chosen on the dev questions** (it tied "blend" on
answer-ready and was better on MRR and refusals).

| Run | answer ready | held-out | evidence in context (held-out) | MRR | follow-up | unanswerable refused by gate |
|---|---|---|---|---|---|---|
| Without reranker | 0.85 | 0.86 | 0.91 | 0.76 | 0.75 | 0.33 |
| Blend | 0.88 | 0.91 | 0.95 | 0.80 | 0.875 | 0.33 |
| **Replace (default)** | **0.90** | **0.95** | **1.00** | 0.80 | **1.00** | 0.42 |

Typos (0.50), Hinglish (0.83) and scenarios (1.00) did not move. Retrieval time
rose from a median 34 ms to **771 ms** (95th percentile 1,240 ms).

**The reranker score was rejected as a refusal threshold.** On dev questions,
unanswerable ones scored as high as +4.9 while questions whose evidence was
present scored as low as -8.7. Being on-topic is not the same as containing the
answer, and any cut-off would have been fitted to one or two questions.

**Generated answers with the reranker on**, for the 12 unanswerable questions
and the 9 that were retrieval failures before it:

| | Result |
|---|---|
| Unanswerable, declined | 12 / 12 |
| Earlier failures: answered with the gold facts | 4 / 9 (was 2 / 9) |
| Earlier failures: declined | 4 / 9 |
| Answered without the gold facts | 0 |
| Not scored (network connection error) | 1 |

The four answered ones were also read by hand. The other 20 sampled answerable
questions were **not** re-run with the reranker.

Chat memory was also checked in a browser (version-pair database): after "What
is the Lead Bank Scheme?", the question "and when was it started?" was answered
"December 1969" with verified citations.

## Still open

1. **Retry with a rewritten query** before declining.
2. **The keyword gate** still refuses some questions whose evidence ranked first.
3. **Typos** are unimproved, and the Hinglish glossary is small.
4. **Independent questions** from someone who did not build the system.
5. The figure check cannot catch a real number attached to the wrong thing.
