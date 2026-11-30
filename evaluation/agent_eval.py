"""Measure the agent layer end to end, through the real HTTP API.

Uploads a fixed corpus into a SEPARATE database as two fresh accounts, asks
every question in a JSONL set, and reports each measure separately with its
sample size. Nothing here can change what the system answers.

  python -m evaluation.agent_eval --db niyamsetu_hackathon \
      --set data/annotations/agent-eval/builder_set.jsonl --label builder
  python -m evaluation.agent_eval --offline --set ...   # intent accuracy only, no DB, no model

Measures (each only over the items labelled for it):
  intent_exact          predicted intent set == expected set
  intent per label      precision / recall
  tool_selection        expected tools are a subset of the tools used
  tool_argument_valid   tool calls not rejected as INVALID_ARGUMENTS
  document_resolution   the document the answer is about == expected
  answered_when_answerable / refused_when_unanswerable / clarified_when_ambiguous
  answer_contains       a lenient correctness proxy: an expected phrase is in the
                        answer. NOT answer correctness judged by a person.
  citation_valid        citations passing the independent verifier / checked
  eligibility_status    overall verdict == expected (rules decide; this checks routing
                        and fact reading, not the rules' legal correctness)
  comparison_ok         a verified change table came back
  end_to_end            every applicable check for the item passed
Retrieval Recall@K and MRR are measured by evaluation/ask_eval.py and not repeated.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import statistics
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]

CORPUS = {
    "A": [("data/eval_corpus/raw/aicte.pdf", "AICTE Internship Policy: Guidelines & Procedures", "aicte", "2019", None),
          ("data/version_pairs/raw/rbi-master-circular-minority-communities-credit_2018-07-02.pdf",
           "RBI Master Circular - Credit Facilities to Minority Communities", "rbi-minority", "2018", "2018-07-02"),
          ("data/version_pairs/raw/rbi-master-circular-minority-communities-credit_2019-07-01.pdf",
           "RBI Master Circular - Credit Facilities to Minority Communities", "rbi-minority", "2019", "2019-07-01"),
          ("data/eval_corpus/raw/pmusp.pdf", "PM-USP Central Sector Scheme of Scholarship Guidelines", "pmusp", "2024", None)],
    "B": [("data/eval_corpus/raw/kcc.pdf", "Kisan Credit Card (PIB backgrounder)", "kcc", "March 2026", None),
          ("data/eval_corpus/raw/pmkisan.pdf", "PM-KISAN Operational Guidelines", "pmkisan", "2019", None)],
}


def load(path: str) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def offline(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    from backend.app.agents.intent import classify_intents

    exact = sum(set(classify_intents(i["question"], {"occupation": "Student"})[0].intents) == set(i["expected_intents"])
                for i in items)
    return {"intent_exact": f"{exact}/{len(items)}", "intent_exact_rate": round(exact / len(items), 3)}


def _norm(text: str) -> str:
    """Lower-case, with the model's no-break spaces and hyphens made plain."""
    import re

    text = text.lower().replace(" ", " ").replace(" ", " ").replace("‑", "-").replace("–", "-")
    return re.sub(r"\s+", " ", text)


def rate(hits: int, n: int) -> Dict[str, Any]:
    return {"n": n, "hits": hits, "rate": round(hits / n, 3) if n else None}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", required=True)
    parser.add_argument("--db")
    parser.add_argument("--label", default="builder")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    items = load(args.set)
    if args.offline:
        print(json.dumps(offline(items), indent=2))
        return 0
    if not args.db:
        parser.error("--db is required unless --offline")

    from backend.app.db.config import load_dotenv

    load_dotenv()
    os.environ["NIYAMSETU_DB_NAME"] = args.db
    os.environ.pop("NIYAMSETU_DATABASE_URL", None)
    os.environ["NIYAMSETU_PROCESSED_DIR"] = f"data/{args.db}/processed"
    os.environ["NIYAMSETU_RAW_DIR"] = f"data/{args.db}/raw"
    os.environ["NIYAMSETU_RAG_WARMUP"] = "0"
    from fastapi.testclient import TestClient

    from backend.app.api.main import create_app

    client = TestClient(create_app())
    tag = secrets.token_hex(3)
    headers: Dict[str, Dict[str, str]] = {}
    groups: Dict[str, str] = {}
    for who, (occupation, age) in {"A": ("Student", "18–25"), "B": ("Farmer", "41–60")}.items():
        r = client.post("/api/register", json={
            "contact": f"agenteval-{who}-{tag}@example.test", "password": secrets.token_urlsafe(18),
            "full_name": f"Eval {who}", "state": "Punjab", "age_group": age, "primary_occupation": occupation})
        headers[who] = {"Authorization": "Bearer " + r.json()["token"]}
        for path, title, group, label, published in CORPUS[who]:
            with open(ROOT / path, "rb") as fh:
                data = {"title": title, "document_group": group, "version_label": label}
                if published:
                    data["publication_date"] = published
                r = client.post("/api/documents/ingest", headers=headers[who], data=data,
                                files={"file": (Path(path).name, fh, "application/pdf")})
            assert r.status_code in (200, 201), r.text[:200]
            groups[group] = r.json()["document_id"]
    client.post("/api/ask", headers=headers["A"], json={"question": "warm up", "external": False})
    for _ in range(150):
        if (client.get("/api/ask/status").json().get("retrieval") or {}).get("dense_state") != "loading":
            break
        time.sleep(2)

    rows = []
    for item in items:
        body: Dict[str, Any] = {"question": item["question"], "history": item.get("history") or [], "external": False}
        if item.get("context"):
            body["context_document_id"] = groups[item["context"]]
        if item.get("scope"):
            body["document_id"] = groups[item["scope"]]
        started = time.perf_counter()
        r = client.post("/api/agent/ask?stream=false", headers=headers[item["who"]], json=body)
        seconds = time.perf_counter() - started
        data = r.json() if r.status_code == 200 else {}
        agent = data.get("agent") or {}
        rows.append({"item": item, "status_code": r.status_code, "seconds": round(seconds, 2), "data": data,
                     "agent": agent})
        print(f"{item['id']} {r.status_code} {seconds:5.1f}s intents={agent.get('intents')} "
              f"tools={agent.get('tools')} suff={data.get('sufficient_evidence')}")
        # Groq free tier: 8,000 tokens/minute on the answer model.
        if (agent.get("metrics") or {}).get("llm_calls"):
            time.sleep(4)

    report = score(rows, groups)
    report.update({"set": args.set, "label": args.label, "items": len(items), "date": date.today().isoformat(),
                   "database": args.db})
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.out:
        Path(args.out).write_text(json.dumps({"report": report, "rows": rows}, indent=2, ensure_ascii=False,
                                             default=str), encoding="utf-8")
    return 0


def score(rows: List[Dict[str, Any]], groups: Dict[str, str]) -> Dict[str, Any]:
    c = Counter()
    n = Counter()
    per_label = {k: Counter() for k in ("tp", "fp", "fn")}
    failures: List[str] = []
    seconds, llm, tokens = [], [], []
    tool_calls = tool_invalid = 0
    cited_valid = cited_checked = 0
    for row in rows:
        item, data, agent = row["item"], row["data"], row["agent"]
        ok = row["status_code"] == 200
        checks: Dict[str, bool] = {}
        got = set(agent.get("intents") or [])
        want = set(item["expected_intents"])
        checks["intent"] = got == want
        for label in got | want:
            per_label["tp" if label in got and label in want else "fp" if label in got else "fn"][label] += 1
        if item.get("expected_tools"):
            checks["tools"] = set(item["expected_tools"]) <= set(agent.get("tools") or [])
        metrics = agent.get("metrics") or {}
        tool_calls += metrics.get("tool_calls", 0)
        tool_invalid += sum(1 for e in metrics.get("tool_errors") or [] if e == "INVALID_ARGUMENTS")
        if item.get("expected_document"):
            doc = (agent.get("document") or {}).get("document_id") or next(
                (x["document_id"] for x in data.get("citations") or []), None)
            if item["expect"] != "refuse":
                checks["document"] = doc == groups[item["expected_document"]]
        expect = item["expect"]
        if expect == "answer":
            checks["answered"] = bool(data.get("sufficient_evidence"))
            if item.get("answer_contains"):
                checks["contains"] = any(_norm(p) in _norm(data.get("answer") or "") for p in item["answer_contains"])
        elif expect == "refuse":
            checks["refused"] = not data.get("sufficient_evidence")
        elif expect == "clarify":
            checks["clarified"] = data.get("kind") == "clarification"
        elif expect == "compare":
            comp = agent.get("comparison") or {}
            checks["comparison"] = comp.get("status") == "compared" and all(
                r.get("verified") for r in comp.get("rows") or [])
        if item.get("expected_eligibility"):
            verdicts = [e.get("status") for e in data.get("eligibility") or []]
            checks["eligibility"] = bool(verdicts) and verdicts[0] == item["expected_eligibility"]
        v = agent.get("verification") or {}
        cited_valid += v.get("valid", 0)
        cited_checked += v.get("checked", 0)
        if v.get("status") in ("unverified", "partially_verified"):
            checks["verification"] = False
        for key, value in checks.items():
            n[key] += 1
            c[key] += bool(value)
        e2e = ok and all(checks.values())
        n["end_to_end"] += 1
        c["end_to_end"] += e2e
        if not e2e:
            failures.append(f"{item['id']}: " + ", ".join(k for k, v in checks.items() if not v))
        seconds.append(row["seconds"])
        llm.append(metrics.get("llm_calls", 0))
        tokens.append(metrics.get("prompt_tokens", 0) + metrics.get("completion_tokens", 0))

    labels = sorted(set(per_label["tp"]) | set(per_label["fp"]) | set(per_label["fn"]))
    q = sorted(seconds)
    return {
        "intent_exact": rate(c["intent"], n["intent"]),
        "intent_per_label": {l: {"precision": round(per_label["tp"][l] / max(per_label["tp"][l] + per_label["fp"][l], 1), 3),
                                 "recall": round(per_label["tp"][l] / max(per_label["tp"][l] + per_label["fn"][l], 1), 3),
                                 "support": per_label["tp"][l] + per_label["fn"][l]} for l in labels},
        "tool_selection": rate(c["tools"], n["tools"]),
        "tool_argument_valid": rate(tool_calls - tool_invalid, tool_calls),
        "document_resolution": rate(c["document"], n["document"]),
        "answered_when_answerable": rate(c["answered"], n["answered"]),
        "answer_contains_expected_phrase": rate(c["contains"], n["contains"]),
        "refused_when_unanswerable": rate(c["refused"], n["refused"]),
        "clarified_when_ambiguous": rate(c["clarified"], n["clarified"]),
        "eligibility_status": rate(c["eligibility"], n["eligibility"]),
        "comparison_ok": rate(c["comparison"], n["comparison"]),
        "citation_valid": rate(cited_valid, cited_checked),
        "end_to_end": rate(c["end_to_end"], n["end_to_end"]),
        "latency_seconds": {"p50": q[len(q) // 2] if q else None, "p95": q[int(len(q) * 0.95) - 1] if q else None,
                            "max": q[-1] if q else None},
        "llm_calls_per_request": round(statistics.mean(llm), 2) if llm else None,
        "tokens_per_request": round(statistics.mean(tokens), 1) if tokens else None,
        "requests_without_any_model_call": rate(sum(1 for x in llm if x == 0), len(llm)),
        "failures": failures,
    }


if __name__ == "__main__":
    sys.exit(main())
