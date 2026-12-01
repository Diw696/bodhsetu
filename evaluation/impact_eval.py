"""Measure the Policy Impact system on real version pairs with hand-labelled expectations.

  python -m evaluation.impact_eval --db niyamsetu_hackathon --dump      # print the changed passages to label
  python -m evaluation.impact_eval --db niyamsetu_hackathon --out evaluation/impact-eval/<date>.json

Pairs are uploaded into a SEPARATE database (default the test one) through the
real ingestion code, compared by the real engine, and every labelled change is
looked up by a phrase from its own text. Each measure is reported with its
sample size. The personas are test inputs, not users.

Measures:
  change_type / direction     exact match with the label
  groups                      precision and recall of directly affected groups
  verdict                     per persona, exact match
  missing_info                expected missing facts reported, for POSSIBLE verdicts
  citation_validity           evidence quotes that are verbatim in their clause with resolved pages
  explanation checks          per pair, Rohit's explanation: final status and any claim the checker
                              would reject, unknown marker or unsupported figure in what is shown
  latency, model calls, tokens
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
LABELS = ROOT / "data" / "annotations" / "impact-eval" / "labels.jsonl"

PAIRS = {
    "pmkisan": ("PM-KISAN Operational Guidelines", "eval-pmkisan",
                [("data/eval_corpus/raw/pmkisan_2019-06-21.pdf", "2019-06-21"),
                 ("data/eval_corpus/raw/pmkisan_2020-03-29.pdf", "2020-03-29")]),
    "rbi_minority": ("RBI Master Circular - Credit Facilities to Minority Communities", "eval-rbi-minority",
                     [("data/version_pairs/raw/rbi-master-circular-minority-communities-credit_2018-07-02.pdf", "2018-07-02"),
                      ("data/version_pairs/raw/rbi-master-circular-minority-communities-credit_2019-07-01.pdf", "2019-07-01")]),
}

PERSONAS = {
    # Land ownership deliberately unknown. Education and income are carried but no
    # rule reads them yet: signup income is not family income (assessor.py).
    "rohit": ({"primary_occupation": "Farmer", "state": "Rajasthan", "district": "Jodhpur",
               "residence_area": "Rural", "age_group": "18–25", "education_level": "Higher secondary",
               "income_band": "Below ₹1 lakh"}, {}),
    "rohit_no_nri_owns_land": ({"primary_occupation": "Farmer", "state": "Rajasthan", "district": "Jodhpur",
                                "age_group": "18–25"}, {"nri_family": "no", "owns_farmland": "yes"}),
    "student_pb": ({"primary_occupation": "Student", "state": "Punjab", "age_group": "18–25"}, {}),
    "msme_mh": ({"primary_occupation": "Self-employed / Business owner", "state": "Maharashtra"}, {}),
}


def setup(db: str) -> Dict[str, Dict[str, str]]:
    """Upload both pairs (idempotent: a stored file is reused) and return their version ids."""
    import secrets

    from fastapi.testclient import TestClient

    from backend.app.api.main import create_app

    client = TestClient(create_app())
    r = client.post("/api/register", json={"contact": f"impacteval-{secrets.token_hex(3)}@example.test",
                                            "password": secrets.token_urlsafe(18), "full_name": "Impact Eval"})
    headers = {"Authorization": "Bearer " + r.json()["token"]}
    out = {}
    for key, (title, group, files) in PAIRS.items():
        ids = []
        for path, published in files:
            with open(ROOT / path, "rb") as fh:
                resp = client.post("/api/documents/ingest", headers=headers, files={"file": (Path(path).name, fh, "application/pdf")},
                                   data={"title": title, "document_group": group, "version_label": published[:4],
                                         "publication_date": published})
            body = resp.json()
            assert resp.status_code in (200, 201), body
            ids.append(body["version_id"])
        out[key] = {"base": ids[0], "compare": ids[1]}
    return out


def _service(db_url: str, with_model: bool):
    from backend.app.comparison.service import ComparisonService
    from backend.app.impact.repository import ImpactStore
    from backend.app.impact.service import ImpactService

    provider = None
    if with_model:
        from backend.app.watch.service import _model_provider

        provider = _model_provider()

    class NoStore(ImpactStore):  # measure fresh work every time
        ready = False

    return ImpactService(db_url, ComparisonService(db_url), store=NoStore(db_url), provider=provider)


def find(impacts, label) -> Any:
    phrase = label["match"]["text"].lower()
    for impact in impacts:
        if label["match"].get("category") and impact.category != label["match"]["category"]:
            continue
        hay = " ".join([impact.headline] + [e.quote for e in impact.evidence]).lower()
        if phrase in re.sub(r"\s+", " ", hay):
            return impact
    return None


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="niyamsetu_hackathon")
    parser.add_argument("--dump", action="store_true")
    parser.add_argument("--no-model", action="store_true", help="Rules only: no labelling or explanation calls.")
    parser.add_argument("--out")
    args = parser.parse_args()

    from backend.app.db.config import database_url, load_dotenv

    load_dotenv()
    os.environ["NIYAMSETU_DB_NAME"] = args.db
    os.environ.pop("NIYAMSETU_DATABASE_URL", None)
    os.environ["NIYAMSETU_PROCESSED_DIR"] = f"data/{args.db}/processed"
    os.environ["NIYAMSETU_RAW_DIR"] = f"data/{args.db}/raw"
    os.environ["NIYAMSETU_RAG_WARMUP"] = "0"
    url = database_url()
    pairs = setup(args.db)

    from backend.app.impact.assessor import Person
    from backend.app.impact.explainer import explain_impacts, overclaims, pick_for_explanation
    from backend.app.impact.service import missing_summary

    service = _service(url, with_model=not args.no_model)
    extracted, timings = {}, {}
    for key, ids in pairs.items():
        started = time.perf_counter()
        extracted[key], _ = service.pair_impacts(ids["base"], ids["compare"], refresh=True)
        timings[key] = round((time.perf_counter() - started) * 1000)

    if args.dump:
        for key, impacts in extracted.items():
            print(f"\n######## {key} ########")
            for i in impacts:
                if i.tier == "minor":
                    continue
                print(f"\n[{i.category} | {i.tier}] {i.headline[:110]}")
                for e in i.evidence[:3]:
                    print(f"   {e.side.upper()} p.{e.page_start}: {e.quote[:260]}")
        return 0

    labels = [json.loads(line) for line in LABELS.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows, n = [], {}
    hit = {k: 0 for k in ("found", "type", "direction", "missing")}
    tot = {k: 0 for k in ("found", "type", "direction", "missing")}
    tp = fp = fn = 0
    verdict_hits, verdict_total = {}, {}
    ev_ok = ev_total = 0
    for label in labels:
        impact = find(extracted[label["pair"]], label)
        tot["found"] += 1
        row = {"id": label["id"], "found": impact is not None}
        if impact is None:
            rows.append(row)
            continue
        hit["found"] += 1
        exp = label["expected"]
        for field in ("type", "direction"):
            if field in exp:
                tot[field] += 1
                got = impact.change_type if field == "type" else impact.direction
                row[field] = {"expected": exp[field], "got": got}
                hit[field] += got == exp[field]
        if "groups" in exp:
            got = {g.group for g in impact.affected_groups if g.role == "direct"}
            want = set(exp["groups"])
            tp += len(got & want)
            fp += len(got - want)
            fn += len(want - got)
            row["groups"] = {"expected": sorted(want), "got": sorted(got)}
        for e in impact.evidence:
            ev_total += 1
            ev_ok += e.verified
        row["verdicts"] = {}
        for persona, wanted in (exp.get("verdicts") or {}).items():
            profile, facts = PERSONAS[persona]
            a = __import__("backend.app.impact.assessor", fromlist=["assess"]).assess(
                impact, Person(profile, facts), scheme_groups=impact.scheme_groups)
            verdict_total[persona] = verdict_total.get(persona, 0) + 1
            verdict_hits[persona] = verdict_hits.get(persona, 0) + (a.verdict == wanted)
            row["verdicts"][persona] = {"expected": wanted, "got": a.verdict, "reason": a.reason}
            for key in (exp.get("missing") or {}).get(persona, []):
                tot["missing"] += 1
                got_missing = {m["key"] for m in a.missing_facts}
                hit["missing"] += key in got_missing
        rows.append(row)

    # Explanations for Rohit, one per pair, through the real checker.
    explanations = {}
    for key, ids in pairs.items():
        person = Person(*PERSONAS["rohit"])
        impacts, assessments, _ = service.assess_pair("", person, ids["base"], ids["compare"])
        pairs_ = list(zip(impacts, assessments))
        started = time.perf_counter()
        result = explain_impacts(pairs_, service.provider, profile=person.profile, missing=missing_summary(assessments))
        chosen = pick_for_explanation(pairs_)
        shown_markers = set(re.findall(r"\[(E\d+)\]", result["text"]))
        explanations[key] = {"status": result["status"], "ms": round((time.perf_counter() - started) * 1000),
                             "overclaims_in_shown_text": overclaims(result["text"], chosen),
                             "unknown_markers_in_shown_text": sorted(shown_markers - set(result["markers"])),
                             "rejected_drafts": result.get("rejected", []), "usage": result["usage"],
                             "words": len(result["text"].split()), "text": result["text"]}

    def rate(a, b):
        return {"n": b, "hits": a, "rate": round(a / b, 3) if b else None}

    by_persona = {p: rate(verdict_hits[p], verdict_total[p]) for p in verdict_total}
    report = {
        "date": date.today().isoformat(), "labels": str(LABELS.relative_to(ROOT)), "labelled_changes": len(labels),
        "labelled_by": "the builder of the system (not independent); see data/annotations/impact-eval/README.md",
        "found_by_phrase": rate(hit["found"], tot["found"]),
        "change_type": rate(hit["type"], tot["type"]),
        "direction": rate(hit["direction"], tot["direction"]),
        "groups": {"precision": round(tp / (tp + fp), 3) if tp + fp else None,
                   "recall": round(tp / (tp + fn), 3) if tp + fn else None, "tp": tp, "fp": fp, "fn": fn},
        "verdict_by_persona": by_persona,
        "verdict_overall": rate(sum(verdict_hits.values()), sum(verdict_total.values())),
        "missing_info_reported": rate(hit["missing"], tot["missing"]),
        "citation_validity": rate(ev_ok, ev_total),
        "explanations": {k: {kk: v for kk, v in e.items() if kk != "text"} for k, e in explanations.items()},
        "unsupported_claims_shown": sum(len(e["overclaims_in_shown_text"]) + len(e["unknown_markers_in_shown_text"])
                                        for e in explanations.values()),
        "extraction_ms": timings,
        "model_usage_extraction": service.usage,
        "changes_extracted": {k: len(v) for k, v in extracted.items()},
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    misses = [r for r in rows if not r["found"] or any(v["expected"] != v["got"] for v in r.get("verdicts", {}).values())
              or any(r.get(f, {}).get("expected") != r.get(f, {}).get("got") for f in ("type", "direction") if f in r)]
    print("\nDISAGREEMENTS:")
    for r in misses:
        print(" ", json.dumps(r, ensure_ascii=False)[:400])
    for k, e in explanations.items():
        print(f"\nEXPLANATION ({k}, {e['status']}):\n{e['text']}")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"report": report, "rows": rows,
                                              "explanations": explanations}, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
