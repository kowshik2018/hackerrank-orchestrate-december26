"""Entry point — runs the hybrid agent over all scored requests and writes output.csv.

Pipeline per case:
  1. Deterministic evidence retrieval + metric calculation (Python).
  2. Deterministic allocation plan (ranking, caps, budget invariant).
  3. LLM reasoning agent reviews the packet + plan, produces creative
     recommendations, comparison findings, evidence refs and rationale
     (requires credentials; degrades with an explicit, logged failure —
     never silently replaced by deterministic text).
  4. Deterministic serializer writes the row; post-write validation.

Usage:
  python code/main.py                # full scored run (500 requests)
  python code/main.py --samples      # run the 37 sample requests instead
  python code/main.py --limit N      # first N requests only
  python code/main.py --no-llm       # deterministic rows only (rationale
                                     # marked as agent-unavailable; NOT for
                                     # final submission)
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from code.config import OUTPUT_CSV, TRACE_DIR, llm_config, run_config
from code.data.repository import Repository, RepositoryError
from code.analysis.allocation import evaluate_candidates
from code.analysis.planner import build_plan, Plan, Allocation, check_budget_invariant
from code.analysis.decision_metrics import decision_metric_rows
from code.analysis.comparisons import analyze_comparison, list_comparisons
from code.analysis.output_writer import build_row, write_csv, validate_csv
from code.analysis.reservations import evaluate_reservations, select_reservation
from code.agent.tools import build_evidence_packet, extract_signed_contribution_terms
from code.analysis.metrics import cents_to_usd


def load_requests(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def process_case(repo: Repository, case: dict, llm, trace_writer) -> dict:
    """Full per-case pipeline. Returns the output row dict."""
    case_id = case["case_id"]
    as_of = case["as_of"]
    campaign_id = case["campaign_id"]
    t0 = time.time()

    scopes = repo.get_case_scopes(case_id)

    # Financial terms stated in the question (e.g. "signed contribution ...
    # $22 per qualifying unit for ad_09") override empty structured columns.
    signed_terms = extract_signed_contribution_terms(case.get("question") or "")
    eff_case = dict(case)
    if signed_terms and not str(case.get("outcome_value_usd") or "").strip():
        eff_case["_signed_terms"] = signed_terms

    candidates, deliveries = evaluate_candidates(repo, eff_case, scopes, as_of, campaign_id)

    # Reservation family: full-budget mutually exclusive alternatives with
    # signed finance terms in ad_limits.reason. Gated on the explicit
    # question phrasing so incidental "signed" ad-limit text does not
    # override ordinary observed-spend planning.
    question_l = (case.get("question") or "").lower()
    is_reservation_case = (
        "full-budget alternatives" in question_l
        and ("use at most one" in question_l or "at most one" in question_l)
    )
    reservation_plan = None
    options = evaluate_reservations(repo, case, scopes, as_of) if is_reservation_case else []
    if is_reservation_case and len(options) >= 2:
        sel = select_reservation(options)
        budget_cents = int(round(float(case["budget_usd"]) * 100))
        reservation_plan = Plan(case_id=case_id)
        if sel is not None:
            reservation_plan.allocations.append(Allocation(
                ad_variant_id=sel.ad_id,
                scope_id=sel.scope_id,
                allocation_cents=sel.reservation_price_cents,
                reason=f"projected net value {round(sel.net_value, 2)} "
                       f"({sel.projected_outcomes} projected outcomes at "
                       f"${sel.contribution_per_outcome}/order)",
            ))
        else:
            reservation_plan.notes.append(
                "no reservation option has positive net value / passes secondary limit; budget left unallocated")
        reservation_plan.unallocated_cents = budget_cents - sum(
            a.allocation_cents for a in reservation_plan.allocations)

    if reservation_plan is not None:
        plan = reservation_plan
    else:
        plan = build_plan(eff_case, candidates)
    if not check_budget_invariant(plan, int(round(float(case["budget_usd"]) * 100))):
        raise RuntimeError(f"{case_id}: budget invariant violated")

    dm_rows = decision_metric_rows(eff_case, candidates)
    packet = build_evidence_packet(repo, eff_case)

    creative: list[dict] = []
    comparisons: list[dict] = []
    evidence_refs: list[dict] = []
    rationale = ""
    agent_errors: list[str] = []

    if llm is not None:
        from code.agent.orchestrator import run_agent
        result = run_agent(llm, repo, case, packet)
        decision = result.decision
        creative = decision.get("creative_recommendations") or []
        comparisons = decision.get("comparisons") or []
        evidence_refs = decision.get("evidence_refs") or []
        rationale = decision.get("rationale") or ""
        agent_errors = result.errors
    else:
        # No-LLM mode: mechanically derived fallback row, explicitly marked.
        rationale = (
            "[agent unavailable — deterministic fallback, not for submission] "
            f"Funded {len(plan.allocations)} placement(s) by confirmed "
            f"{case.get('objective')} evidence at cutoff {as_of}; "
            f"{len(plan.rejected)} candidate(s) rejected; "
            f"unallocated budget left where evidence was pending or caps bound."
        )
        # Deterministic evidence refs from the plan's own sources
        ref_ids: list[str] = []
        for c in candidates:
            q = c.metrics.qualifying_outcomes
            if q:
                ref_ids += q.source_ids
            if c.metrics.secondary:
                ref_ids += c.metrics.secondary.source_ids
        evidence_refs = [{"source_id": sid, "detail": "metric evidence used in decision"}
                         for sid in dict.fromkeys(ref_ids)]
        # Deterministic analyzed comparisons for relevant completed tests
        delivery_ids = {d["delivery_id"] for d in deliveries}
        for comp_id in list_comparisons(repo):
            rows = repo.query("ab_tests", "SELECT delivery_id, arm_id FROM ab_tests WHERE comparison_id = ?", (comp_id,))
            if {r["delivery_id"] for r in rows} & delivery_ids:
                a = analyze_comparison(repo, comp_id, as_of, case.get("success_event"),
                                       case.get("secondary_metric"))
                if a and a.visible:
                    comparisons.append(_analyzed_comparison(a, case))
                    evidence_refs.append({"source_id": comp_id, "detail": "completed comparison visible at cutoff"})

    if agent_errors:
        rationale = f"[agent issues: {'; '.join(agent_errors)}] {rationale}".strip()

    row = build_row(case, plan, dm_rows, creative, comparisons,
                    _dedupe_refs(evidence_refs), rationale)

    if trace_writer:
        trace_writer({
            "case_id": case_id,
            "packet": packet,
            "plan": plan.to_dict(),
            "decision_metrics": dm_rows,
            "creative": creative,
            "comparisons": comparisons,
            "evidence_refs": row["evidence_refs_json"],
            "rationale": rationale,
            "agent_errors": agent_errors,
            "elapsed_s": round(time.time() - t0, 2),
        })
    return row


def _analyzed_comparison(a, case: dict) -> dict:
    arms_sorted = sorted(a.arms, key=lambda x: x.arm_id)
    finding_parts = []
    for arm in arms_sorted:
        cpo = (arm.spend_cents / arm.outcomes) if (arm.outcomes and arm.spend_cents) else None
        seg = f"{arm.arm_id}: {arm.outcomes} outcomes"
        if cpo:
            seg += f" at ${cpo:.2f} per outcome"
        if arm.secondary_value is not None:
            seg += f", {case.get('secondary_metric')} {arm.secondary_value}%"
            if arm.secondary_status == "pending":
                seg += " (pending)"
        finding_parts.append(seg)
    if a.multiple_elements_changed:
        note = "Multiple elements changed between arms; treat as a full-ad comparison."
    elif a.isolated_element:
        note = f"The test isolated: {a.isolated_element}."
    else:
        note = "Changed elements could not be isolated from the recorded design text."
    return {
        "status": "analyzed",
        "comparison_id": a.comparison_id,
        "arms": [x.arm_id for x in arms_sorted],
        "varied": a.varied_elements or ["see recorded changed_element text"],
        "held_fixed": ["see recorded held_fixed text"],
        "finding": ". ".join(finding_parts) + ". " + note,
    }


def _dedupe_refs(refs: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for r in refs:
        sid = r.get("source_id")
        if sid and sid not in seen:
            seen[sid] = {"source_id": sid, "detail": r.get("detail") or ""}
    return list(seen.values())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", action="store_true", help="run 37 sample requests")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--out", type=str, default=None)
    args = ap.parse_args()

    repo = Repository()
    repo.verify_schema()

    requests_path = run_config.sample_requests_csv if args.samples else run_config.requests_csv
    requests = load_requests(requests_path)
    if args.limit:
        requests = requests[: args.limit]

    llm = None
    if not args.no_llm:
        from code.agent.llm_client import LLMClient, LLMUnavailable
        try:
            llm = LLMClient()
        except LLMUnavailable as e:
            print(f"LLM UNAVAILABLE: {e}", file=sys.stderr)
            print("Falling back to --no-llm deterministic rows. NOT FOR SUBMISSION.", file=sys.stderr)
            print("Set LLM_API_KEY (or ANTHROPIC_API_KEY) and rerun for the scored run.", file=sys.stderr)
            args.no_llm = True

    out_path = Path(args.out) if args.out else OUTPUT_CSV
    TRACE_DIR.mkdir(exist_ok=True)
    trace_file = TRACE_DIR / f"traces_{out_path.stem}.jsonl"

    rows: list[dict] = []
    failures: list[str] = []
    n = len(requests)
    with open(trace_file, "w", encoding="utf-8") as tf:
        def trace_writer(obj: dict):
            tf.write(json.dumps(obj, ensure_ascii=False) + "\n")

        for i, case in enumerate(requests, 1):
            try:
                rows.append(process_case(repo, case, llm, trace_writer))
                if i % 25 == 0 or i == n:
                    print(f"[{i}/{n}] processed", flush=True)
            except Exception as e:
                failures.append(case["case_id"])
                print(f"FAILED {case['case_id']}: {type(e).__name__}: {e}", file=sys.stderr)

    write_csv(rows, out_path)
    problems = validate_csv(out_path, [c["case_id"] for c in requests])
    print(f"\nWrote {out_path} with {len(rows)} rows")
    print(f"Validation problems: {problems if problems else 'none'}")
    if failures:
        print(f"Failed cases ({len(failures)}): {failures}")
    return 1 if failures or problems else 0


if __name__ == "__main__":
    sys.exit(main())
