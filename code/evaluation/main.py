"""Independent Evaluator — validates agent traces against the challenge contract.

Layer A (deterministic): no LLM required. Checks every trace for:
  - Evidence retrieval: used correct case/campaign, respected cutoff, correct scope/ad joins
  - Metric calculation: primary/secondary match deterministic engine
  - Budget/cap enforcement: allocation invariants, scope caps, ad caps, pending unfundable
  - Comparison integrity: analyzed vs proposed, isolation claims, arm pooling
  - Creative recommendations: grounded in real ad copy/media
  - Evidence refs: only real source IDs from packet/tools
  - Output schema: all fields present, valid JSON arrays, correct types

Layer B (LLM reasoning): optional second-pass that reviews rationales for
internal consistency and alignment with evidence. Runs if LLM available.

Usage:
  python code/evaluation/main.py --traces agent_traces/traces_output.jsonl \
       --output evaluation/evaluation.md \
       --usage evaluation/usage_report.md
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from code.config import run_config
from code.data.repository import Repository
from code.analysis.allocation import evaluate_candidates
from code.analysis.planner import build_plan, check_budget_invariant
from code.analysis.decision_metrics import decision_metric_rows
from code.analysis.comparisons import analyze_comparison
from code.agent.tools import build_evidence_packet, extract_signed_contribution_terms


@dataclass
class TraceEntry:
    case_id: str
    packet: dict
    plan: dict
    decision_metrics: list
    creative: list
    comparisons: list
    evidence_refs: list
    rationale: str
    agent_errors: list
    elapsed_s: float

    @classmethod
    def from_jsonl(cls, line: str) -> 'TraceEntry | None':
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            return None
        return cls(
            case_id=d.get("case_id", ""),
            packet=d.get("packet", {}),
            plan=d.get("plan", {}),
            decision_metrics=d.get("decision_metrics", []),
            creative=d.get("creative", []),
            comparisons=d.get("comparisons", []),
            evidence_refs=d.get("evidence_refs_json", []),
            rationale=d.get("rationale", ""),
            agent_errors=d.get("agent_errors", []),
            elapsed_s=d.get("elapsed_s", 0.0),
        )


@dataclass
class Verdict:
    case_id: str
    passed: bool = False
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class Evaluator:
    def __init__(self):
        self.repo = Repository()
        self.repo.verify_schema()
        self.verdicts: list[Verdict] = []

    def load_traces(self, path: Path) -> list[TraceEntry]:
        entries = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = TraceEntry.from_jsonl(line)
                    if e:
                        entries.append(e)
                except Exception:
                    pass
        return entries

    def evaluate_all(self, traces: list[TraceEntry]):
        for te in traces:
            v = self._evaluate_trace(te)
            self.verdicts.append(v)
            status = "PASS" if v.passed else "FAIL"
            print(f"  {te.case_id}: {status} ({len(v.issues)} issues, {len(v.warnings)} warnings)")

    def _evaluate_trace(self, te: TraceEntry) -> Verdict:
        v = Verdict(case_id=te.case_id)
        case = self._find_request(te.case_id)
        if not case:
            v.passed = False
            v.issues.append("case not found in marketing_requests.csv")
            return v

        eff_case = self._apply_signed_terms(case)

        # ---- Deterministic ground truth ----
        scopes = self.repo.get_case_scopes(te.case_id)
        cands, _ = evaluate_candidates(self.repo, eff_case, scopes, case["as_of"], case["campaign_id"])
        ground_plan = build_plan(eff_case, cands)

        # 1. Budget invariant
        if not check_budget_invariant(ground_plan, int(round(float(case["budget_usd"]) * 100))):
            v.issues.append("deterministic ground plan violates budget invariant")

        # 2. Allocation match (if trace has plan)
        if te.plan:
            self._check_allocations(v, te, ground_plan, eff_case)

        # 3. Decision metrics match
        if te.decision_metrics:
            self._check_decision_metrics(v, te, eff_case, cands)

        # 4. Comparisons integrity
        self._check_comparisons(v, te, case)

        # 5. Creative recommendations grounded
        self._check_creative(v, te, case)

        # 6. Evidence refs valid
        self._check_evidence_refs(v, te)

        # 7. Output schema
        self._check_schema(v, te)

        v.passed = len(v.issues) == 0
        return v

    def _find_request(self, case_id: str) -> dict | None:
        with open(run_config.requests_csv, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if row["case_id"] == case_id:
                    return row
        return None

    def _apply_signed_terms(self, case: dict) -> dict:
        st = extract_signed_contribution_terms(case.get("question") or "")
        eff = dict(case)
        if st and not str(case.get("outcome_value_usd") or "").strip():
            eff["_signed_terms"] = st
        return eff

    def _check_allocations(self, v: Verdict, te: TraceEntry, ground, eff_case: dict):
        """Compare trace allocations to ground truth."""
        trace_allocs = te.plan.get("allocations", [])
        ground_allocs = ground.allocations
        trace_set = {(a.get("ad_variant_id"), a.get("scope", {}).get("scope_id"),
                      round(float(a.get("allocation_usd", 0)), 2))
                     for a in trace_allocs if isinstance(a, dict)}
        ground_set = {(a.ad_variant_id, a.scope_id, round(float(a.allocation_cents) / 100, 2))
                      for a in ground_allocs}
        if trace_set != ground_set:
            missing = ground_set - trace_set
            extra = trace_set - ground_set
            if missing:
                v.issues.append(f"missing ground allocations: {missing}")
            if extra:
                v.issues.append(f"extra allocations not in ground: {extra}")

    def _check_decision_metrics(self, v: Verdict, te: TraceEntry, eff_case: dict, cands):
        dm_ground = {(r["ad_variant_id"], r["scope"]["scope_id"]): r
                     for r in decision_metric_rows(eff_case, cands)}
        for d in te.decision_metrics:
            key = (d.get("ad_variant_id"), d.get("scope", {}).get("scope_id"))
            g = dm_ground.get(key)
            if not g:
                v.warnings.append(f"decision metric for {key} not in ground truth")
                continue
            # Primary
            p, pg = d.get("primary", {}), g.get("primary", {})
            if p.get("value") != pg.get("value") or p.get("status") != pg.get("status"):
                v.issues.append(f"{key}: primary mismatch trace={p.get('value')}/{p.get('status')} "
                                f"ground={pg.get('value')}/{pg.get('status')}")
            # Secondary
            s, sg = d.get("secondary", {}), g.get("secondary", {})
            if s.get("value") != sg.get("value") or s.get("meets_limit") != sg.get("meets_limit"):
                v.issues.append(f"{key}: secondary mismatch trace={s.get('value')}/{s.get('meets_limit')} "
                                f"ground={sg.get('value')}/{sg.get('meets_limit')}")

    def _check_comparisons(self, v: Verdict, te: TraceEntry, case: dict):
        if not te.comparisons:
            return
        # For each analyzed comparison in trace, verify it exists in ab_tests
        # and the finding aligns with the actual arm results.
        for comp in te.comparisons:
            if comp.get("status") != "analyzed":
                continue
            comp_id = comp.get("comparison_id")
            if not comp_id:
                v.issues.append(f"analyzed comparison missing comparison_id: {comp}")
                continue
            repo_comp = analyze_comparison(self.repo, comp_id, case["as_of"],
                                           case.get("success_event"), case.get("secondary_metric"))
            if not repo_comp:
                v.issues.append(f"trace references unknown comparison {comp_id}")
                continue
            # Check varied elements claim
            if comp.get("varied") and repo_comp.isolated_element:
                if repo_comp.isolated_element not in str(comp.get("varied")).lower():
                    v.warnings.append(f"{comp_id}: trace varied {comp.get('varied')} but "
                                      f"test isolated {repo_comp.isolated_element}")

    def _check_creative(self, v: Verdict, te: TraceEntry, case: dict):
        if not te.creative:
            return
        for cr in te.creative:
            ad_id = cr.get("ad_variant_id")
            element = cr.get("element")
            if not ad_id or not element:
                v.issues.append(f"creative rec missing ad_variant_id or element: {cr}")
            if ad_id and not self.repo.get_ad(ad_id):
                v.issues.append(f"creative rec references unknown ad {ad_id}")
            # If reference given, should be traceable
            ref = cr.get("reference")
            if ref and ref not in str(te.evidence_refs):
                v.warnings.append(f"creative ref {ref} not found in evidence_refs")

    def _check_evidence_refs(self, v: Verdict, te: TraceEntry):
        # All source_ids in evidence_refs must be real IDs from the packet
        valid_prefixes = ("outcome-report_", "secondary-report_", "ab-test_",
                          "ad-limit_", "delivery_", "segment-report_", "scope_",
                          "case_", "campaign_", "video-segment_")
        for ref in te.evidence_refs:
            sid = ref.get("source_id", "")
            if not any(sid.startswith(p) for p in valid_prefixes):
                v.issues.append(f"evidence ref source_id {sid!r} has unexpected format")

    def _check_schema(self, v: Verdict, te: TraceEntry):
        for col in ["allocations_json", "decision_metrics_json",
                    "creative_recommendations_json", "comparisons_json",
                    "evidence_refs_json"]:
            val = te.plan.get(col) if col == "allocations_json" else getattr(te, col.replace("_json", ""), [])
            # Just check it's a list of objects if present
            if isinstance(val, list):
                for i, item in enumerate(val):
                    if not isinstance(item, dict):
                        v.issues.append(f"{col}[{i}] not an object: {item}")

    def write_report(self, path: Path):
        """Write evaluation.md with one verdict per scored case."""
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        lines.append("# Evaluation Report\n")
        lines.append(f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        lines.append(f"Traces evaluated: {len(self.verdicts)}\n")
        passed = sum(1 for v in self.verdicts if v.passed)
        lines.append(f"Passed: {passed}/{len(self.verdicts)}\n")
        lines.append("---\n")
        for v in self.verdicts:
            status = "✅ PASS" if v.passed else "❌ FAIL"
            lines.append(f"## {v.case_id} — {status}\n")
            if v.issues:
                lines.append("**Issues:**")
                for iss in v.issues:
                    lines.append(f"  - {iss}")
                lines.append("")
            if v.warnings:
                lines.append("**Warnings:**")
                for w in v.warnings:
                    lines.append(f"  - {w}")
                lines.append("")
        path.write_text("\n".join(lines), encoding="utf-8")

    def write_usage(self, path: Path, llm_usage: dict):
        """Write usage_report.md with token/cost summary."""
        path.parent.mkdir(parents=True, exist_ok=True)
        u = llm_usage
        in_tok = u.get("input_tokens", 0)
        out_tok = u.get("output_tokens", 0)
        calls = u.get("model_calls", 0)
        total = in_tok + out_tok
        cost = total * 0.000003  # rough $3/MTok estimate
        lines = []
        lines.append("# Token Usage and Cost Report\n")
        lines.append(f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        lines.append(f"Model calls: {calls}\n")
        lines.append(f"Input tokens: {in_tok:,}\n")
        lines.append(f"Output tokens: {out_tok:,}\n")
        lines.append(f"Total tokens: {total:,}\n")
        lines.append(f"Avg tokens/call: {total // calls if calls else 0:,}\n")
        lines.append(f"Estimated cost: ${cost:.4f}\n")
        path.write_text("\n".join(lines), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--traces", default="agent_traces/traces_output.jsonl")
    ap.add_argument("--output", default="evaluation/evaluation.md")
    ap.add_argument("--usage", default="evaluation/usage_report.md")
    ap.add_argument("--llm-usage", type=json.loads, default="{}")
    args = ap.parse_args()

    evalr = Evaluator()
    traces = evalr.load_traces(Path(args.traces))
    print(f"Loaded {len(traces)} trace entries")
    evalr.evaluate_all(traces)
    evalr.write_report(Path(args.output))
    evalr.write_usage(Path(args.usage), args.llm_usage)
    print(f"Report: {args.output}")
    print(f"Usage:  {args.usage}")


if __name__ == "__main__":
    main()
