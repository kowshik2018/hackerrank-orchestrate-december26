"""Output CSV writer — exact challenge contract.

Header order fixed; _json cells are compact single-line JSON arrays of
objects; UTF-8; LF line endings; null vs 0 semantics enforced at
serialization.
"""
from __future__ import annotations

import csv
import json
import io
from pathlib import Path

from code.analysis.planner import Plan
from code.analysis.metrics import cents_to_usd

HEADER = [
    "case_id", "allocations_json", "unallocated_budget_usd",
    "decision_metrics_json", "creative_recommendations_json",
    "comparisons_json", "evidence_refs_json", "rationale",
]


def _compact(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def build_row(case: dict, plan: Plan, decision_metrics: list[dict],
              creative: list[dict], comparisons: list[dict],
              evidence_refs: list[dict], rationale: str) -> dict[str, str]:
    return {
        "case_id": case["case_id"],
        "allocations_json": _compact([a.to_dict() for a in plan.allocations]),
        "unallocated_budget_usd": _num(cents_to_usd(plan.unallocated_cents)),
        "decision_metrics_json": _compact(decision_metrics),
        "creative_recommendations_json": _compact(creative),
        "comparisons_json": _compact(comparisons),
        "evidence_refs_json": _compact(evidence_refs),
        "rationale": rationale,
    }


def _num(v) -> str:
    if v is None:
        return "null"
    f = float(v)
    return str(int(f)) if f == int(f) else repr(f)


def write_csv(rows: list[dict], path: Path) -> None:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=HEADER, lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow(r)
    path.write_text(buf.getvalue(), encoding="utf-8", newline="")


def validate_csv(path: Path, expected_case_ids: list[str]) -> list[str]:
    """Independent post-write validation. Returns list of problems."""
    problems: list[str] = []
    text = path.read_text(encoding="utf-8")
    if "\r\n" in text:
        problems.append("CRLF line endings found")
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames != HEADER:
        problems.append(f"header mismatch: {reader.fieldnames}")
    seen: list[str] = []
    for i, row in enumerate(reader, start=2):
        seen.append(row["case_id"])
        for col in ["allocations_json", "decision_metrics_json",
                    "creative_recommendations_json", "comparisons_json",
                    "evidence_refs_json"]:
            raw = row[col]
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as e:
                problems.append(f"row {i} {col}: invalid JSON: {e}")
                continue
            if not isinstance(parsed, list):
                problems.append(f"row {i} {col}: not an array")
            elif parsed and not all(isinstance(x, dict) for x in parsed):
                problems.append(f"row {i} {col}: non-object member")
            if "\n" in raw:
                problems.append(f"row {i} {col}: newline inside JSON cell")
        try:
            float(row["unallocated_budget_usd"])
        except ValueError:
            problems.append(f"row {i}: unallocated_budget_usd not numeric")
    dupes = {c for c in seen if seen.count(c) > 1}
    if dupes:
        problems.append(f"duplicate case_ids: {sorted(dupes)}")
    missing = set(expected_case_ids) - set(seen)
    extra = set(seen) - set(expected_case_ids)
    if missing:
        problems.append(f"missing case_ids: {sorted(missing)[:10]}{'...' if len(missing) > 10 else ''}")
    if extra:
        problems.append(f"extra case_ids: {sorted(extra)[:10]}{'...' if len(extra) > 10 else ''}")
    return problems
