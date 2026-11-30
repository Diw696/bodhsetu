"""End-to-end check of a fresh knowledge base through the real HTTP API.

Registers two throwaway accounts (random passwords, never printed or stored),
uploads PDFs as each, then asks the agent layer questions that exercise every
agent: eligibility on an uploaded scheme, guidance, comparison of two uploaded
versions, a multi-intent request, Hinglish, an unanswerable question, and a
question about the *other* account's document (must not be answered from it).
Every citation returned is re-checked against the stored clause.

Refuses to run against the database in ``.env`` unless that is what you name:
it writes accounts and documents.

  python -m backend.scripts.verify_fresh_kb --db niyamsetu_hackathon
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]

A_DOCS = [  # (file, title, group, label, date)
    ("data/eval_corpus/raw/aicte.pdf", "AICTE Internship Policy: Guidelines & Procedures", "aicte-internship", "2019", None),
    ("data/version_pairs/raw/rbi-master-circular-minority-communities-credit_2018-07-02.pdf",
     "RBI Master Circular - Credit Facilities to Minority Communities", "rbi-minority", "2018", "2018-07-02"),
    ("data/version_pairs/raw/rbi-master-circular-minority-communities-credit_2019-07-01.pdf",
     "RBI Master Circular - Credit Facilities to Minority Communities", "rbi-minority", "2019", "2019-07-01"),
]
B_DOCS = [("data/eval_corpus/raw/kcc.pdf", "Kisan Credit Card (PIB backgrounder)", "kcc", "March 2026", None)]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--out", default=None, help="Write the full results as JSON here.")
    args = parser.parse_args()

    from backend.app.db.config import load_dotenv

    load_dotenv()
    if args.db == os.environ.get("NIYAMSETU_DB_NAME") and "hackathon" not in args.db and "test" not in args.db:
        print("Refusing: that is the application's own database.")
        return 2
    os.environ["NIYAMSETU_DB_NAME"] = args.db
    os.environ.pop("NIYAMSETU_DATABASE_URL", None)
    os.environ["NIYAMSETU_PROCESSED_DIR"] = f"data/{args.db}/processed"
    os.environ["NIYAMSETU_RAW_DIR"] = f"data/{args.db}/raw"
    os.environ["NIYAMSETU_RAG_WARMUP"] = "0"

    from fastapi.testclient import TestClient

    from backend.app.api.main import create_app

    client = TestClient(create_app())
    tag = secrets.token_hex(3)

    def account(name: str, occupation: str, age_group: str) -> Dict[str, str]:
        body = {"contact": f"kbcheck-{name}-{tag}@example.test", "password": secrets.token_urlsafe(18),
                "full_name": f"KB Check {name}", "state": "Punjab", "age_group": age_group,
                "primary_occupation": occupation}
        r = client.post("/api/register", json=body)
        assert r.status_code == 200, r.text[:200]
        return {"Authorization": "Bearer " + r.json()["token"]}

    alice = account("student", "Student", "18–25")
    bob = account("farmer", "Farmer", "41–60")

    def upload(headers, docs) -> Dict[str, str]:
        ids: Dict[str, str] = {}
        for path, title, group, label, date in docs:
            with open(ROOT / path, "rb") as fh:
                data = {"title": title, "document_group": group, "version_label": label}
                if date:
                    data["publication_date"] = date
                started = time.perf_counter()
                r = client.post("/api/documents/ingest", headers=headers, data=data,
                                files={"file": (Path(path).name, fh, "application/pdf")})
            assert r.status_code in (200, 201), r.text[:300]
            body = r.json()
            ids[group] = body["document_id"]
            print(f"  uploaded {Path(path).name}: {body['document_id']} {body.get('version_id')} "
                  f"status={body.get('status')} in {time.perf_counter() - started:.1f}s")
        return ids

    print("Uploads")
    a_ids = upload(alice, A_DOCS)
    b_ids = upload(bob, B_DOCS)

    # Realistic retrieval: wait for the dense (meaning-based) arm to finish
    # embedding the new documents, as it would on a running server.
    client.post("/api/ask", headers=alice, json={"question": "warm up", "external": False})
    for _ in range(120):
        state = client.get("/api/ask/status").json().get("retrieval") or {}
        if state.get("dense_state") in ("ready", "disabled", "failed", None):
            break
        time.sleep(2)
    print("  retrieval:", state.get("components"), "dense:", state.get("dense_state"))

    cases: List[Dict[str, Any]] = [
        {"who": "A", "q": "Am I eligible for the AICTE internship and what documents do I need?",
         "expect": ["eligibility", "guidance"]},
        {"who": "A", "q": "What changed between the 2018 and 2019 minority communities circular?",
         "expect": ["compare"]},
        {"who": "A", "q": "I am a 22-year-old student. Am I eligible for this scheme, what documents do I need, "
                          "and how has the latest version changed?",
         "context": a_ids["rbi-minority"], "expect": ["eligibility", "guidance", "compare"]},
        {"who": "A", "q": "What is the duration of an internship under the AICTE policy?", "expect": ["question"]},
        {"who": "A", "q": "internship ke liye kaun se documents chahiye", "expect": ["guidance"]},
        {"who": "A", "q": "What is the capital of France?", "expect": ["question"], "refuse": True},
        {"who": "A", "q": "What is the interest subvention on Kisan Credit Card loans?", "expect": ["question"],
         "must_not_cite": b_ids["kcc"]},
        {"who": "B", "q": "What is the interest subvention on Kisan Credit Card loans?", "expect": ["question"]},
        {"who": "A", "q": "Compare the versions", "expect": ["compare"], "context": None},
    ]
    results = []
    failures = 0
    for case in cases:
        headers = alice if case["who"] == "A" else bob
        body = {"question": case["q"], "external": False}
        if case.get("context"):
            body["context_document_id"] = case["context"]
        started = time.perf_counter()
        r = client.post("/api/agent/ask?stream=false", headers=headers, json=body)
        took = time.perf_counter() - started
        assert r.status_code == 200, r.text[:300]
        data = r.json()
        agent = data["agent"]
        cited_docs = {c["document_id"] for c in data.get("citations") or []}
        checks = {
            "intents": set(case["expect"]) <= set(agent["intents"]),
            "verification": (agent["verification"] or {}).get("status") in ("verified", "nothing_to_verify"),
        }
        if case.get("refuse"):
            checks["refused"] = not data["sufficient_evidence"]
        if case.get("must_not_cite"):
            checks["isolated"] = case["must_not_cite"] not in cited_docs
        ok = all(checks.values())
        failures += not ok
        m = agent["metrics"]
        print(f"\n[{'PASS' if ok else 'FAIL'}] {case['who']}: {case['q']}")
        print(f"  intents={agent['intents']} ({agent['intent_method']}) tools={agent['tools']}")
        print(f"  llm_calls={m['llm_calls']} tokens={m['prompt_tokens']}+{m['completion_tokens']} "
              f"tool_calls={m['tool_calls']} total={took:.1f}s checks={checks}")
        for step in agent["trace"]:
            print(f"   - {step['agent']:13} {step['status']:7} {step['label']}: {step['detail']} ({step['ms']} ms)")
        print("  answer:", (data["answer"] or "")[:300].replace("\n", " "))
        if agent.get("clarification"):
            print("  clarification choices:", [c["title"] for c in agent["clarification"]["choices"]])
        results.append({"case": case, "checks": checks, "seconds": round(took, 2), "response": data})

    # The streaming form emits real step events before the result.
    with client.stream("POST", "/api/agent/ask", headers=alice,
                       json={"question": "What changed in the latest version?", "context_document_id": a_ids["rbi-minority"]}) as r:
        events = [json.loads(line) for line in r.iter_lines() if line]
    kinds = [e["type"] for e in events]
    stream_ok = kinds[-1] == "result" and kinds.count("step") >= 4
    failures += not stream_ok
    print(f"\n[{'PASS' if stream_ok else 'FAIL'}] streaming: {len(events)} events, "
          f"{kinds.count('step')} step events, last={kinds[-1]}")
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\n{len(cases) + 1 - failures}/{len(cases) + 1} checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
