# Policy Impact Intelligence (`backend/app/impact/`)

Built 2026-12-01. BodhSetu's core question — *what changed, and what does it mean
for me?* — answered from verified evidence, with the verdict decided by rules.

## Pipeline

```text
Policy Watch upload / official-source check / manual comparison
  -> verified change rows          comparison/api.collect_comparison + change_table (existing)
  -> Change Impact Extractor       impact/extractor.py   rules; the model only labels untyped substantive rows
  -> Affected Group Identifier     impact/lexicon.py     policy words -> audiences, intermediaries
  -> User Profile Matcher +
     Deterministic Assessor        impact/assessor.py    four verdicts, no model
  -> Evidence verification         every quote verbatim in its clause, page evidence resolved;
                                   Ask re-checks citations against `segments` (verify_citations)
  -> Personal Impact Explainer     impact/explainer.py   one model call, checked; rules fallback
  -> Briefing · What changed · Ask · Policy Watch alerts · My profile
```

## What is extracted per change (`ChangeImpact`)

| Field | How |
|---|---|
| affected groups | `lexicon.AUDIENCES`/`INTERMEDIARIES`, longest phrase first, from the **changed sentences only**. Role: `direct` (subject of a shall/eligible/excluded… sentence), `mentioned`, or `intermediary` (States, banks, departments, insurers, institutions, employers) with `via` = the groups it serves. In a reworded-only or minor row every group is `mentioned`. |
| change type | `BENEFIT OBLIGATION RESTRICTION ELIGIBILITY EXCLUSION FINANCIAL PROCEDURAL DEADLINE ADMINISTRATIVE INFORMATIONAL OTHER`, from the change category and wording cues. |
| direction | `INTRODUCED REMOVED` from the alignment; `INCREASED/DECREASED`, `EXTENDED/SHORTENED` only when both sides' values parse; `TRANSFERRED` for authorities; otherwise `UNCERTAIN`. |
| conditions | State/UT (strict in the changed sentence, *soft* when only named elsewhere in the passage), NRI family member, income-tax payer, government employee, registered professional, cultivable land, pension ≥ amount, rural/urban, Udyam registration, enrolment, plus age/income/marks/percentile via `agents/conditions.py`. |
| dates | each with its kind: `publication`, `revision`, `effective`, `deadline`, `temporary_extension`, `other`, from the words before it. A revision date is never called effective. |
| evidence | every claim cites `ImpactEvidence`: verbatim sentence, side (old/new), document, version, clause, page, `verified`. At most four sentences per side. |
| confidence | `LOW` if the match is uncertain or any evidence failed; `MEDIUM` if typed `OTHER`, needs review, or model-labelled. |

**The model** (`label_with_model`) is asked only for rows the rules left `OTHER`/`UNCERTAIN`,
only in substantive categories (new/removed provision, numbers, money, limits, periods,
obligations), at most 6 per pair. It must answer from the controlled lists; it may never
set `INTRODUCED`/`REMOVED`; a group it names is accepted only if its words are in the evidence.

## The four verdicts (`assessor.assess`) — no model

| Verdict | When |
|---|---|
| `DIRECT_IMPACT` | the changed sentence names the person's group, every stated condition is met by a known fact, the evidence verified, and the row is not "needs review". |
| `POSSIBLE_IMPACT` | the group matches but a condition is unknown; only mentioned; "beneficiaries" (being a farmer ≠ being a beneficiary); reaches them through an intermediary; a soft State limit; or the wording changed but its meaning is unclear. |
| `NO_DEMONSTRATED_IMPACT` | limited to another State or group; a confirmed fact rules it out; administrative; wording/revision only. Always worded *"The reviewed policy text does not show this provision applying to your current profile."* |
| `INSUFFICIENT_EVIDENCE` | uncertain passage match; evidence not pinned to its page; the text does not say whom it affects. |

Data rules: a missing fact is unknown, never false. Occupation never implies land, income
or family facts. Signup income is not used as family income. A confirmed value outranks a
contradicting signup range. Each assessment stores matched facts, missing facts (with the
question to ask), evidence ids, path (`direct`/`indirect`/`mentioned`), `inputs_hash` and
`assessment_version`.

## Freshness and storage (migration `0004_policy_impact.sql`)

* `change_impacts` — per (version pair, row, extractor version). Reused by every account.
* `impact_assessments` — per (account, pair, row). `inputs_hash` covers the extraction, the
  profile, the confirmed facts and the rules version: a mismatch recomputes, so a stale
  verdict is never served. Saving or forgetting a fact also deletes the account's rows
  (`persona/api._invalidate_impacts`). Upserts skip unchanged inputs (idempotent).
  `dismissed_at` hides an update for that account only.
* Both reference `document_versions(public_id)` `ON DELETE CASCADE`. The reset tool
  (`scripts/knowledge_base.py`) knows both tables.

## API

| Path | |
|---|---|
| `GET /api/impact?base_version_id=&compare_version_id=` | every change's impact and the caller's verdict, counts, profile used, missing facts |
| `POST /api/impact/explain` | the checked plain-language explanation, with `[E#]` markers → clause and page |
| `GET /api/impact/briefing` | across the caller's policies (latest consecutive pair each): relevant updates, counts, missing facts |
| `POST /api/impact/dismiss` | hide / restore one update |
| `GET /api/impact/facts` | facts used (signup vs confirmed) and still missing |

Another account's version is a 404. Anonymous callers get verdicts for an empty profile and nothing is stored.

## Agent tools (same registry as every other tool; 15 in total)

`extract_change_impacts`, `identify_affected_groups`, `assess_user_policy_impact`,
`explain_policy_impact` (the one that may call a model; checked), `retrieve_impact_evidence`,
`refresh_user_impact_assessments`. The `impact` intent ("how does this affect me", "which
changes matter to my family", "why is this relevant to my profile", "what are you missing about
me", "does the new rule apply to farmers in Rajasthan" → a hypothetical reader with no saved
facts) runs assess → explain; the explanation's citations are re-verified against `segments`.

## The explainer's checks

Given only verdicts, one-line summaries, reasons with **confirmed values replaced by their
names** (saved facts never go to a model), the signup occupation and State, and one quote per
change. A draft is rejected — once, then a rules-written text is used — if it has an unknown
marker, a figure not in the evidence, a sentence stronger than its verdict ("you are
eligible/excluded", "this applies to you", "does not affect you"), or more than 190 words. The
first name is added outside the model.

## Policy Watch

Steps are now: Watcher → Reader → Comparator → Verifier → **Impact extractor** → Explainer →
Matcher → Notifier. The Matcher reassesses every account that follows **or holds** the policy
(and can see it). Followers always get the alert, now saying how many changes may concern them
and why; holders who do not follow are alerted only for a `DIRECT`/`POSSIBLE` verdict on an
important or needs-review change. One alert per account per version pair (existing constraint).

## Measured (builder-labelled — not independent)

`python -m evaluation.impact_eval --db niyamsetu_hackathon` on 18 labelled changes from
PM-KISAN 21.6.2019 → 29.03.2020 and the RBI minority-communities circular 2018 → 2019,
four personas (`data/annotations/impact-eval/`), 2026-12-01:

| Measure | Result |
|---|---|
| verdict (72 persona × change checks) | 64/72 (0.889); all 8 misses: "insufficient evidence" where the label says "no demonstrated impact" (uncertain matches) |
| change type / direction | 14/18 / 17/18 |
| directly affected groups | precision 0.31, recall 0.80 |
| expected missing facts reported | 2/2 |
| evidence quotes verbatim with resolved pages | 65/65 |
| unsupported claims shown in explanations | 0 (2 explanations, both passed their checks) |
| extraction | 1.4 s (PM-KISAN, 28 changes) / 1.6 s (RBI, 5); 4 model calls, 1,788 + 349 tokens |
| explanation | 1 model call each, ~850–1,060 prompt tokens |
| repeat view of a pair | ~16 ms, 0 model calls (cached extraction, reused assessments) |

The same labeller wrote the rules and the labels: this is a regression set. An
independent labeller is needed before quoting accuracy.

**Policy Watch, live, on the RBI Lead Bank Scheme circular 2018 → 2019** (153 verified
changes, mostly district-to-bank tables): the first version surfaced **53** changes as
"may affect you" for a Rajasthan farmer, because every table row naming a bank became an
indirect path. Indirect paths now need operative wording (shall, must, eligible, paid…)
and, for dates, a deadline or effective date: **3** remain. PM-KISAN's 7 were unaffected
and the labelled verdicts stayed at 64/72.

## Limitations

* Group identification is lexical; precision is low (0.31) because a provision naming
  several groups marks them all. Indirect paths exist only for listed intermediaries.
* Conditions cover the patterns listed above; others are missed rather than misread.
* "Needs review" wording changes are capped at *possible*: the system cannot tell an edit
  that changes meaning from one that does not, beyond the editorial rules.
* State limits stated elsewhere in a passage are soft: they produce *possible*, not a
  confident yes or no.
* The explainer's wording is checked for markers, figures, overclaims and length — not
  for every possible misstatement. The verdicts and evidence are the record.
* Only the latest consecutive pair of each policy feeds the Briefing.
