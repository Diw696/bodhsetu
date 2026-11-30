# Ask evaluation set

72 questions over a frozen corpus of 9 real documents (`corpus.json`, pinned by
SHA-256). Run with `python -m evaluation.ask_eval --label <name>`.

| Category | n | What it tests |
|---|---|---|
| direct | 20 | Asks in the document's own words |
| paraphrase | 16 | Everyday wording |
| scenario | 6 | "My parents earn 3 lakh. Can I apply?" |
| followup | 8 | Needs the previous question ("what about its age limit?") |
| hinglish | 6 | Romanised Hindi |
| typo | 4 | Misspellings |
| unanswerable | 12 | The documents do not answer it: the right reply is to decline |

## Fields

- `split`: `dev` (45, may be tuned against) or `heldout` (27). Assigned by
  position within each category, before any run. `--show-failures` prints dev
  failures only.
- `evidence`: a list of groups. Each group is a list of alternative snippets
  copied from the document. All groups must reach the model; any alternative
  satisfies its group. Matching ignores everything except letters and digits.
- `answer`: the same shape, for the facts a correct answer states.

## Rules for adding questions

1. Read the document and copy the snippet from it. The scorer refuses to run if
   a snippet is not in its document.
2. Gold evidence is text, never a clause id, so that re-chunking cannot break it.
3. Do not add synonyms or glossary entries to the system just to pass a question
   you can see failing, and never for a held-out one.

## Limitations

- **One annotator, who also built the system being measured.** The questions
  were written knowing how retrieval works. Held-out failures were not inspected
  while tuning, but the held-out questions are not independent: the same author
  wrote them. A teammate writing 30 fresh questions would be far stronger
  evidence than anything here.
- Small: 72 questions, 9 documents. One question moves a category by up to 25
  points.
- Answer scoring is a string check for the gold facts. It does not notice a
  wrong extra claim beside a right one.
