# Policy impact evaluation set

`labels.jsonl` — 18 changes from two real version pairs, each labelled with the
expected change type, direction, directly affected groups, and an impact verdict
for four test personas. Run it with:

```
python -m evaluation.impact_eval --db niyamsetu_hackathon --out evaluation/impact-eval/<date>.json
```

| Pair | Source PDFs (git-ignored) | Changes labelled |
|---|---|---|
| PM-KISAN Operational Guidelines, revised 21.6.2019 → 29.03.2020 | `data/eval_corpus/raw/pmkisan_2019-06-21.pdf`, `pmkisan_2020-03-29.pdf` | 13 |
| RBI Master Circular, Credit Facilities to Minority Communities, 2018 → 2019 | `data/version_pairs/raw/...-2018-07-02.pdf`, `...-2019-07-01.pdf` | 5 |

Personas (test inputs, not users): `rohit` — farmer, Jodhpur, Rajasthan, 18–25,
nothing else confirmed; `rohit_no_nri_owns_land` — the same, having confirmed no
NRI family member and owning cultivable land; `student_pb` — student, Punjab;
`msme_mh` — business owner, Maharashtra.

## How the labels were made — read before quoting a number

* **Labelled by the person who built the system.** The labels were written from
  the passages themselves (`--dump` prints them), before looking at the system's
  verdicts, but the labeller knows the rules. This is a regression and sanity
  set, **not an independent accuracy measurement**.
* Each change is found by a phrase from its own text (`match.text`) plus its
  category; a label the system no longer produces is reported as not found.
* The wording-only changes (`pk-08`–`pk-10`) are labelled "no demonstrated
  impact" on purpose: a formatting edit to an exclusion list changes nothing for
  anyone. The system caps such rows at "possible" because it cannot tell
  formatting from meaning in a reworded passage; the disagreement is the point.
* "Groups" means *directly affected* citizen groups as the labeller reads the
  changed sentence; intermediaries (States, banks) are not counted.

## Making it independent

A teammate who has not read `backend/app/impact/` should label a third pair the
same way (one line per change, from `--dump` output), then add it to `PAIRS` in
`evaluation/impact_eval.py`. Only then is a verdict accuracy worth quoting.
