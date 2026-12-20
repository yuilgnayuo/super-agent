"""Replay job evidence against explicit expectations. No model or production DB required."""

import argparse
import json
from pathlib import Path


def score(record, expected):
    state = record["state"]
    result = state.get("result") or {}
    budget = state.get("budget") or {}
    calls = budget.get("calls", [])
    events = record["events"]
    observed = {e["data"].get("event") for e in events}
    names = sorted(item["name"] for item in result.get("artifacts", []))
    checks = result.get("checks", {})
    tests = {
        "status": state["status"] == expected.get("status", "completed"),
        "events": [e["id"] for e in events] == list(range(1, state["last_event_id"] + 1)),
        "required_events": set(expected.get("events", [])) <= observed,
        "artifacts": names == sorted(expected.get("files", [])),
        "tokens": sum(c["tokens"] for c in calls)
        == budget.get("tokens", 0)
        <= expected.get("max_tokens", 10**9),
        "cost": sum(c["tokens"] * c["rate"] for c in calls)
        == budget.get("cost_microusd", 0)
        <= expected.get("max_cost_microusd", 10**12),
        "answer": all(
            word in (state.get("final_answer") or "") for word in expected.get("contains", [])
        ),
    }
    if expected.get("closed_loop"):
        tests["acceptance"] = all(
            checks.get(k) is True
            for k in ("nodes", "delivery", "capabilities", "reconciled", "semantic")
        )
        tests["criteria"] = bool(result.get("contract", {}).get("criteria"))
    return dict(
        passed=all(tests.values()),
        checks=tests,
        tokens=budget.get("tokens", 0),
        cost_microusd=budget.get("cost_microusd", 0),
    )


def evaluate(cases):
    scores = [score(record, expected) for record, expected in cases]
    if not scores:
        raise ValueError("至少需要一个评测案例")
    passed = sum(s["passed"] for s in scores)
    return dict(
        cases=len(scores),
        passed=passed,
        success_rate=passed / len(scores),
        results=scores,
        tokens=sum(s["tokens"] for s in scores),
        cost_microusd=sum(s["cost_microusd"] for s in scores),
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    manifest = parser.parse_args().manifest
    cases = json.loads(manifest.read_text(encoding="utf-8-sig"))
    report = evaluate(
        (json.loads((manifest.parent / c["record"]).read_text(encoding="utf-8-sig")), c["expected"])
        for c in cases
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["passed"] != report["cases"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
