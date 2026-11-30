# Persona memory, change table and Policy Watch

Built 2026-11-30. Migration `0003_persona_and_watch.sql` adds four tables and
alters nothing.

## 1. Persona memory (`backend/app/persona/`)

| File | Job |
|---|---|
| `facts.py` | Reads facts from chat messages. Rules only. |
| `rules.py` | Eligibility for PM-USP, PM Internship and PM-KISAN. |
| `chat.py` | What a chat turn does with memory. |
| `repository.py`, `api.py` | Per-account storage and `/api/me/*`. |

- A fact read from chat is only **proposed**. It is used once the user confirms.
- Questions and hypotheticals are ignored. So is one parent's pay: it is not
  family income.
- "Am I eligible…?" is answered by rules, with no model call.
- All 16 conditions carry a verbatim quote and page. A test checks each one
  against the PDF (it skips if the git-ignored PDFs are absent).
- Verdicts are `not_eligible`, `needs_info` or `meets_checked`. The system never
  says "you are eligible", and lists what it cannot check.
- A signup age *range* decides a rule only when the whole range is on one side.
  Signup income is not used: it does not say whose income it is.
- Caste, religion, disability and health are not collected.
- Saved facts are never added to a model prompt or an outside request. A typed
  question *is* sent to the model, including anything written in it.

## 2. Change table (`backend/app/comparison/change_table.py`)

`POST /api/compare/table`. Rows are built by rules from Compare's alignment:
money, percentages, dates, periods, named bodies, obligation words, reference
numbers, and new or removed provisions.

- **Verifier:** every value must be in the clause it cites and that clause's page
  evidence must resolve, otherwise the row is rejected.
- **Set aside and counted:** spacing-only differences, headings, moved text and
  unreadable text. Only dates and reference numbers are treated as moved
  silently; any other value found elsewhere is kept, marked "probably moved",
  ranked last and withheld from the summary.
- **"About you?"** means the passage *mentions* your kind of reader, not that the
  change applies to you.
- **Plain-words summary** (optional): written by the model from the differing
  values only. A sentence with a figure not in the table is retried once, then
  removed.

On the RBI Minority Communities circular (2018 → 2019) it reduces 32 reworded
and 9 new passages to **5 rows**, setting aside 23 spacing-only, 2 headings and
13 moved. This is one pair, checked by eye. **It is not an accuracy figure.**

## 3. Policy Watch (`backend/app/watch/`)

| Agent | Job | Uses a model |
|---|---|---|
| Watcher | Is the file really new? (SHA-256) | no |
| Reader | Extract, segment, store as the next version, link `supersedes` | no |
| Comparator | Align clauses | no |
| Verifier | Check each change against both texts | no |
| Explainer | Plain-language summary, figure-checked with one retry | **yes** |
| Matcher | Followers, and what mentions each | no |
| Notifier | In-app alerts, one per account per version pair | no |

The trace is written to the database as each step happens, and the page polls it.
Triggers: uploading a new issue; "Check the official source"; or a timer
(`NIYAMSETU_WATCH_INTERVAL_HOURS`, off by default). Fetching is limited to the
allowlisted official hosts. Following never grants access, and only an owner can
add an issue. **Nothing is sent outside the app**: no email or SMS.

This is an agent **workflow with a fixed order**, not autonomous agents choosing
their own steps. Say it that way.

## Verified

- 1,809 tests pass, including account separation against real PostgreSQL.
- End to end on the test database with the real model: two accounts get
  different verdicts and cannot see each other's data; a new RBI issue raises
  exactly one alert; the same file again raises none.
- In a browser: a live 7-agent run, an alert and its table, the chat memory
  card, the eligibility card, the profile page and the Compare table.

## Found while testing, and fixed

The first AI summaries stated **false changes** ("a deadline was extended", "a
note was added") while passing the figure check, because the figure check cannot
judge wording. Causes: a category named "Dates and deadlines", values that had
only moved being shown as removed, and the model being given two surrounding
sentences that came from different parts of a clause. All three are fixed, and
the summary is labelled "only figures are checked, not the wording".

## Limitations

- **Summary wording is not verified.** Treat the table and source pages as the
  record.
- Three schemes only. Their documents are dated: the PM Internship rules are the
  **October 2024 pilot**; PM-KISAN is the **21.6.2019** revision.
- **The official PM-KISAN link in `registry.py` returned HTTP 404** on
  2026-11-30, so "Add to my documents" for it fails until a working official
  address is found.
- Fact reading is narrow on purpose and will miss many phrasings.
- The change table inherits Compare's limits: no alignment accuracy figure, and
  tables are flattened (D-12).
- Source checks only help where the official file changes at the same address.
- Passwords use salted scrypt, session tokens are stored as fingerprints, and
  sign-in is rate limited (2026-11-30). Still missing before any public
  deployment: password reset, contact verification, HTTPS. See the README.
- **Demo:** five wrong passwords for one account from one machine block that
  account there for 5 minutes. Restarting the server clears it.

## Demo script (about 4 minutes)

1. Register a **student**. In Ask, type `My family earns 3 lakh a year`, press
   **Yes, remember**, and do the same for `I am in the 86th percentile`.
2. On **My Profile**, answer *regular course* and *no other scholarship*. PM-USP
   turns to "All checked conditions met". Open a "Source, page" line.
3. Register a **farmer** in another browser window. Type
   `My family earns 9 lakh a year`, confirm, then ask
   `Can I apply for the PM-USP scholarship?` → **Not eligible**, with the quote.
4. As either user, **Add Document**: the 2018 Minority Communities circular
   (publication date 2018-07-02). On **Policy Watch**, follow it.
5. Upload the 2019 circular under "A new issue arrived", date 2019-07-01, and
   let the audience watch the agents. Open the alert.

The two PDFs are in `data/version_pairs/raw/`. A file already stored is
rejected as a duplicate, so do not rehearse step 4 with them in the demo
database without deleting the document afterwards.
