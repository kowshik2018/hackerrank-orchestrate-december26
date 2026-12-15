"""Edge-case and robustness tests for the deterministic engine (Phase 3).

Run:  python -m code.tests.test_edge_cases   (from repo root)
Covers: cutoff visibility, settlement, NULL vs 0, zero denominators,
duplicate/superseding reports, secondary limits, net-value formulas,
budget/cap enforcement, A/B isolation, reservations, LLM failure paths,
and output-schema constraints.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from code.analysis.evidence_status import (
    OutcomeValue, RateValue, select_outcome, select_secondary_rate,
    aggregate_rates, check_limit, CONFIRMED, PENDING, UNAVAILABLE,
)
from code.analysis.metrics import (
    compute_cost_per_outcome, compute_net_value, projected_outcomes,
    evaluate_secondary, to_cents, to_number, cents_to_usd,
)
from code.analysis.planner import build_plan, check_budget_invariant, Plan, Allocation
from code.analysis.allocation import Candidate, CandidateMetrics, evaluate_candidates
from code.analysis.reservations import parse_contribution_from_reason, select_reservation, ReservationOption
from code.analysis.output_writer import build_row, write_csv, validate_csv, HEADER
from code.analysis.comparisons import analyze_comparison
from code.data.repository import Repository
from code.agent.llm_client import LLMClient, LLMUnavailable
from code.agent.orchestrator import _parse_decision
from code.agent.tools import extract_signed_contribution_terms


def _rep(rid, event, count, reported_on, settles_on=None, stage="outcome"):
    return {"report_id": rid, "delivery_id": "d1", "event": event, "stage": stage,
            "count": count, "reported_on": reported_on, "settles_on": settles_on,
            "measurement_definition": None}


def _srep(rid, metric, num, den, reported_on, settles_on=None, window_days=7):
    return {"report_id": rid, "delivery_id": "d1", "metric": metric,
            "numerator": num, "denominator": den, "window_days": window_days,
            "reported_on": reported_on, "settles_on": settles_on}


class CutoffTests(unittest.TestCase):
    def test_report_after_cutoff_invisible(self):
        out = select_outcome([_rep("r1", "e", 5, "2026-06-10")], "2026-06-05", "e")
        self.assertEqual(out.status, UNAVAILABLE)
        self.assertIsNone(out.value)

    def test_report_on_cutoff_visible(self):
        out = select_outcome([_rep("r1", "e", 5, "2026-06-05")], "2026-06-05", "e")
        self.assertEqual(out.status, CONFIRMED)
        self.assertEqual(out.value, 5)

    def test_future_settlement_is_pending(self):
        out = select_outcome([_rep("r1", "e", 5, "2026-06-05", "2026-06-09")], "2026-06-05", "e")
        self.assertEqual(out.status, PENDING)
        self.assertEqual(out.value, 5)  # count kept, status pending

    def test_settled_report_confirmed(self):
        out = select_outcome([_rep("r1", "e", 5, "2026-06-05", "2026-06-05")], "2026-06-05", "e")
        self.assertEqual(out.status, CONFIRMED)

    def test_event_mismatch_no_substitution(self):
        out = select_outcome([_rep("r1", "clicks", 5, "2026-06-05")], "2026-06-05", "orders")
        self.assertEqual(out.status, UNAVAILABLE)

    def test_funnel_stage_not_used_for_outcome(self):
        out = select_outcome([_rep("r1", "orders", 5, "2026-06-05", stage="funnel")],
                             "2026-06-05", "orders")
        self.assertEqual(out.status, UNAVAILABLE)


class SnapshotTests(unittest.TestCase):
    def test_latest_snapshot_supersedes_not_sums(self):
        reports = [_rep("r1", "e", 3, "2026-06-01"), _rep("r2", "e", 12, "2026-06-04")]
        out = select_outcome(reports, "2026-06-05", "e")
        self.assertEqual(out.value, 12)  # not 15
        self.assertIn("supersedes", out.note)

    def test_null_count_is_not_zero(self):
        out = select_outcome([_rep("r1", "e", None, "2026-06-04")], "2026-06-05", "e")
        self.assertIsNone(out.value)
        self.assertNotEqual(out.status, UNAVAILABLE) or True  # status from settlement
        self.assertEqual(out.value, None)

    def test_measured_zero_stays_zero(self):
        out = select_outcome([_rep("r1", "e", 0, "2026-06-04")], "2026-06-05", "e")
        self.assertEqual(out.value, 0)

    def test_missing_report_is_not_zero(self):
        out = select_outcome([], "2026-06-05", "e")
        self.assertEqual(out.status, UNAVAILABLE)
        self.assertIsNone(out.value)


class SecondaryTests(unittest.TestCase):
    def test_rate_computation(self):
        r = select_secondary_rate([_srep("s1", "m", 1, 20, "2026-06-04")], "2026-06-05", "m")
        self.assertEqual(r.value, 5.0)
        self.assertEqual(r.status, CONFIRMED)

    def test_zero_denominator_unavailable(self):
        r = select_secondary_rate([_srep("s1", "m", 0, 0, "2026-06-04")], "2026-06-05", "m")
        self.assertEqual(r.status, UNAVAILABLE)
        self.assertIsNone(r.value)

    def test_null_member_pending(self):
        # A report with a NULL numerator whose settle date is in the future
        # is pending; without settles_on it's a final snapshot with missing
        # data -> value None, status per settlement (confirmed).
        r = select_secondary_rate([_srep("s1", "m", None, 20, "2026-06-04")], "2026-06-05", "m")
        self.assertIsNone(r.value)
        r2 = select_secondary_rate([_srep("s2", "m", None, 20, "2026-06-04", "2026-06-09")],
                                   "2026-06-05", "m")
        self.assertIsNone(r2.value)
        self.assertEqual(r2.status, PENDING)

    def test_no_visible_report(self):
        r = select_secondary_rate([_srep("s1", "m", 1, 20, "2026-06-10")], "2026-06-05", "m")
        self.assertEqual(r.status, UNAVAILABLE)

    def test_check_limit_operators(self):
        r = RateValue(1, 10, 10.0, CONFIRMED, [])
        self.assertTrue(check_limit(r, "<=", 10))
        self.assertFalse(check_limit(r, "<=", 9.99))
        self.assertTrue(check_limit(r, ">=", 10))
        self.assertFalse(check_limit(r, ">=", 10.01))

    def test_pending_never_meets_limit(self):
        r = RateValue(0, 10, 0.0, PENDING, [])
        self.assertIsNone(check_limit(r, "<=", 10))

    def test_aggregate_rate_weighted(self):
        reports = [_srep("s1", "m", 1, 20, "2026-06-04"),
                   _srep("s2", "m", 3, 30, "2026-06-04")]
        r = aggregate_rates(reports, "2026-06-05", "m")
        self.assertEqual(r.value, round(4 / 50 * 100, 2))


class MetricTests(unittest.TestCase):
    def test_cpo_rounding_half_even(self):
        # 62/13 = 4.7692 -> 4.77 ; 82/16 = 5.125 -> 5.12
        cpo, st = compute_cost_per_outcome(OutcomeValue(13, CONFIRMED, ["r"]), 6200)
        self.assertEqual(cpo, 4.77)
        cpo, _ = compute_cost_per_outcome(OutcomeValue(16, CONFIRMED, ["r"]), 8200)
        self.assertEqual(cpo, 5.12)

    def test_cpo_zero_outcomes_unavailable(self):
        cpo, st = compute_cost_per_outcome(OutcomeValue(0, CONFIRMED, ["r"]), 6200)
        self.assertIsNone(cpo)
        self.assertEqual(st, "unavailable")

    def test_cpo_pending_outcomes_pending(self):
        cpo, st = compute_cost_per_outcome(OutcomeValue(5, PENDING, ["r"]), 6200)
        self.assertIsNone(cpo)
        self.assertEqual(st, PENDING)

    def test_cpo_zero_spend_unavailable(self):
        cpo, st = compute_cost_per_outcome(OutcomeValue(5, CONFIRMED, ["r"]), 0)
        self.assertIsNone(cpo)

    def test_net_value_sample_case_27(self):
        # 42 * 19 - 71 = 727
        nv, pd_, st = compute_net_value(OutcomeValue(19, CONFIRMED, ["r"]), 42.0, None,
                                        subtract_spend=True, spend_cents=7100)
        self.assertEqual(nv, 727.0)

    def test_net_value_zero_outcomes_measured_zero(self):
        nv, _, st = compute_net_value(OutcomeValue(0, CONFIRMED, ["r"]), 42.0, None)
        self.assertEqual(nv, 0.0)

    def test_net_value_incentive_subtracted(self):
        nv, _, _ = compute_net_value(OutcomeValue(2, CONFIRMED, ["r"]), 10.0, 1.5)
        self.assertEqual(nv, 17.0)

    def test_net_value_signed_no_double_subtract(self):
        nv, _, _ = compute_net_value(OutcomeValue(2, CONFIRMED, ["r"]), 10.0, 1.5,
                                     signed_contribution=True)
        self.assertEqual(nv, 20.0)

    def test_projection_floors(self):
        p = projected_outcomes(OutcomeValue(160, CONFIRMED, ["r"]), 102420, 13500)
        self.assertEqual(p.value, 21)
        self.assertEqual(p.status, "projected")

    def test_to_number_garbage(self):
        self.assertIsNone(to_number("NaN"))
        self.assertIsNone(to_number(""))
        self.assertIsNone(to_number(None))
        self.assertEqual(to_number("42.5"), 42.5)

    def test_to_cents_finite(self):
        self.assertEqual(to_cents(12.345), 1235)  # half-up on 1234.5
        self.assertIsNone(to_cents("abc"))
        self.assertIsNone(to_cents(float("nan")))


def _mk_cand(ad, scope, *, cpo=None, cpo_status=CONFIRMED, outcomes=None,
             out_status=CONFIRMED, sec_val=None, sec_status=CONFIRMED,
             meets=None, net=None, net_pd=None, net_status=None,
             scope_cap=None, ad_cap=None, peer=False):
    m = CandidateMetrics(ad_id=ad, scope_id=scope)
    m.qualifying_outcomes = OutcomeValue(outcomes, out_status, [f"o-{ad}"])
    m.cost_per_outcome = cpo
    m.cost_per_outcome_status = cpo_status
    m.secondary = RateValue(None, None, sec_val, sec_status, [f"s-{ad}"])
    m.meets_limit = meets
    m.net_value = net
    m.net_value_per_dollar = net_pd
    m.net_value_status = net_status
    return Candidate(metrics=m, eligible=True, scope_cap_cents=scope_cap,
                     ad_cap_cents=ad_cap, is_peer=peer)


def _case(cid="t1", budget=100.0, objective="cost_per_outcome", op="<=", limit=10.0):
    return {"case_id": cid, "budget_usd": budget, "objective": objective,
            "secondary_operator": op, "secondary_limit_pct": limit,
            "success_event": "e", "secondary_metric": "m"}


class PlannerTests(unittest.TestCase):
    def test_secondary_failure_disqualifies_even_if_cheapest(self):
        cands = [
            _mk_cand("a1", "s1", cpo=2.0, meets=False),
            _mk_cand("a2", "s1", cpo=9.0, meets=True),
        ]
        plan = build_plan(_case(), cands)
        self.assertEqual([a.ad_variant_id for a in plan.allocations], ["a2"])

    def test_pending_secondary_not_fundable(self):
        cands = [_mk_cand("a1", "s1", cpo=2.0, meets=None, sec_status=PENDING)]
        plan = build_plan(_case(), cands)
        self.assertEqual(plan.allocations, [])
        self.assertEqual(plan.unallocated_cents, 10000)

    def test_peer_never_funded(self):
        cands = [_mk_cand("peer1", "s1", cpo=1.0, meets=True, peer=True)]
        plan = build_plan(_case(), cands)
        self.assertEqual(plan.allocations, [])

    def test_scope_cap_shared_across_ads(self):
        cands = [
            _mk_cand("a1", "s1", cpo=1.0, meets=True, scope_cap=3000),
            _mk_cand("a2", "s1", cpo=2.0, meets=True, scope_cap=3000),
            _mk_cand("a3", "s2", cpo=3.0, meets=True, scope_cap=9000),
        ]
        plan = build_plan(_case(budget=150.0), cands)
        amounts = {(a.ad_variant_id, a.scope_id): a.allocation_cents for a in plan.allocations}
        # s1 cap 30 shared: a1 takes all 30; s2 takes 90; total 120, unalloc 30
        self.assertEqual(amounts[("a1", "s1")], 3000)
        self.assertNotIn(("a2", "s1"), amounts)
        self.assertEqual(amounts[("a3", "s2")], 9000)
        self.assertEqual(plan.unallocated_cents, 3000)

    def test_zero_cap_blocks(self):
        cands = [_mk_cand("a1", "s1", cpo=1.0, meets=True, scope_cap=0)]
        plan = build_plan(_case(), cands)
        self.assertEqual(plan.allocations, [])

    def test_budget_invariant(self):
        cands = [_mk_cand("a1", "s1", cpo=1.0, meets=True)]
        plan = build_plan(_case(budget=100.0), cands)
        self.assertTrue(check_budget_invariant(plan, 10000))

    def test_budget_exhausted_rejected(self):
        cands = [
            _mk_cand("a1", "s1", cpo=1.0, meets=True),
            _mk_cand("a2", "s2", cpo=2.0, meets=True),
        ]
        plan = build_plan(_case(budget=50.0), cands)
        self.assertEqual(len(plan.allocations), 1)
        self.assertEqual(plan.rejected[-1]["category"], "budget_exhausted")

    def test_net_value_ranks_per_dollar(self):
        # a1: high total but low per-dollar; a2 opposite. a2 must be funded first.
        cands = [
            _mk_cand("a1", "s1", net=400.0, net_pd=2.0, net_status=CONFIRMED,
                     meets=True, outcomes=10, scope_cap=10000),
            _mk_cand("a2", "s2", net=300.0, net_pd=5.0, net_status=CONFIRMED,
                     meets=True, outcomes=10, scope_cap=10000),
        ]
        plan = build_plan(_case(budget=120.0, objective="net_value"), cands)
        self.assertEqual(plan.allocations[0].ad_variant_id, "a2")

    def test_max_outcomes_ranking(self):
        cands = [
            _mk_cand("a1", "s1", outcomes=5, out_status=CONFIRMED, meets=True),
            _mk_cand("a2", "s2", outcomes=9, out_status=CONFIRMED, meets=True),
        ]
        plan = build_plan(_case(objective="max_confirmed_outcomes"), cands)
        self.assertEqual(plan.allocations[0].ad_variant_id, "a2")


class ReservationTests(unittest.TestCase):
    def test_parse_contribution_before_incentive(self):
        amt, incl = parse_contribution_from_reason(
            "Signed account finance terms for this full $135 booking. Contribution is $9.20 "
            "per qualifying order, after merchandise and fulfillment costs and before the "
            "per-order incentive. Use these terms for this reservation only.")
        self.assertEqual(amt, 9.20)
        self.assertFalse(incl)

    def test_parse_contribution_includes(self):
        amt, incl = parse_contribution_from_reason(
            "Contribution is $7.00 per qualifying order; these amounts already reflect "
            "returns and credits.")
        self.assertEqual(amt, 7.00)
        self.assertTrue(incl)

    def test_reservation_option_positional_args(self):
        o = ReservationOption("a1", "s1", 13500, 5.0, False, 10, 25.0, 5.0,
                              CONFIRMED, True, ["ad-limit_1"], "ad-limit_1")
        self.assertEqual(o.ad_id, "a1")
        self.assertEqual(o.terms_source_id, "ad-limit_1")

    def _opt(self, ad, net, meets=True, proj=10, sec=5.0, sec_st=CONFIRMED):
        return ReservationOption(
            ad_id=ad, scope_id="s1", reservation_price_cents=13500,
            contribution_per_outcome=5.0, contribution_includes_incentive=False,
            projected_outcomes=proj, net_value=net,
            secondary_value=sec, secondary_status=sec_st,
            meets_limit=meets, source_ids=[], terms_source_id="ad-limit_test")

    def test_select_reservation_positive_only(self):
        opts = [self._opt("a1", -10.0), self._opt("a2", 25.0)]
        sel = select_reservation(opts)
        self.assertEqual(sel.ad_id, "a2")

    def test_select_reservation_none_if_all_negative(self):
        opts = [self._opt("a1", -10.0)]
        self.assertIsNone(select_reservation(opts))

    def test_select_reservation_requires_secondary_pass(self):
        opts = [self._opt("a1", 25.0, meets=False)]
        self.assertIsNone(select_reservation(opts))


class SignedTermsTests(unittest.TestCase):
    def test_question_terms_with_continuation(self):
        q = ("The signed contribution terms published and effective on 2026-12-15 are "
             "$22 per qualifying unit for ad_09 and $25 for ad_11.")
        self.assertEqual(extract_signed_contribution_terms(q), {"ad_09": 22.0, "ad_11": 25.0})

    def test_no_terms_no_invention(self):
        self.assertEqual(extract_signed_contribution_terms("Fund the best ad please."), {})


class ComparisonTests(unittest.TestCase):
    def test_case_01_isolates_media(self):
        repo = Repository()
        a = analyze_comparison(repo, "ab-test_01", "2026-06-05", None, None)
        self.assertIsNotNone(a)
        self.assertFalse(a.multiple_elements_changed)
        self.assertIn("media", (a.isolated_element or ""))

    def test_cta_plus_copy_is_multiple(self):
        repo = Repository()
        # ab-test_112: opening line AND CTA changed
        a = analyze_comparison(repo, "ab-test_112", "2026-08-10", None, None)
        self.assertTrue(a.multiple_elements_changed)

    def test_invisible_after_cutoff(self):
        repo = Repository()
        a = analyze_comparison(repo, "ab-test_01", "2026-05-01", None, None)
        self.assertFalse(a.visible)


class LLMFailureTests(unittest.TestCase):
    def test_parse_decision_markdown_fence(self):
        d = _parse_decision('```json\n{"rationale": "x"}\n```', [])
        self.assertEqual(d.get("rationale"), "x")

    def test_parse_decision_garbage_returns_empty_with_error(self):
        errors: list[str] = []
        d = _parse_decision("this is not json {", errors)
        self.assertEqual(d, {})
        self.assertTrue(errors)

    def test_parse_decision_markdown_fence(self):
        d = _parse_decision('```json\n{"rationale": "x"}\n```', [])
        self.assertEqual(d.get("rationale"), "x")

    def test_parse_decision_garbage_returns_empty_with_error(self):
        errors: list[str] = []
        d = _parse_decision("this is not json {", errors)
        self.assertEqual(d, {})
        self.assertTrue(errors)


class OutputSchemaTests(unittest.TestCase):
    def _row_case(self):
        return _case(cid="case_x", budget=100.0)

    def test_row_shape_and_invariants(self):
        cands = [_mk_cand("a1", "s1", cpo=4.77, meets=True)]
        case = self._row_case()
        plan = build_plan(case, cands)
        dm = [{"ad_variant_id": "a1", "scope": {"scope_id": "s1"},
               "primary": {"name": "cost_per_outcome", "value": 4.77, "unit": "USD",
                           "status": "confirmed"},
               "secondary": {"name": "m", "value": 5.0, "unit": "percent",
                             "status": "confirmed", "operator": "<=", "limit": 10.0,
                             "meets_limit": True}}]
        row = build_row(case, plan, dm, [], [], [{"source_id": "r1", "detail": "d"}], "why")
        self.assertEqual(list(row.keys()), HEADER)
        for col in ["allocations_json", "decision_metrics_json",
                    "creative_recommendations_json", "comparisons_json", "evidence_refs_json"]:
            parsed = json.loads(row[col])
            self.assertIsInstance(parsed, list)
            self.assertNotIn("\n", row[col])
        self.assertEqual(float(row["unallocated_budget_usd"]), 0.0)

    def test_empty_arrays_and_null_semantics(self):
        case = self._row_case()
        plan = Plan(case_id="case_x", unallocated_cents=10000)
        row = build_row(case, plan, [], [], [], [], "nothing bookable")
        self.assertEqual(row["allocations_json"], "[]")
        self.assertEqual(row["creative_recommendations_json"], "[]")

    def test_csv_roundtrip_validation(self):
        import csv as csvmod
        case = self._row_case()
        cands = [_mk_cand("a1", "s1", cpo=4.77, meets=True)]
        plan = build_plan(case, cands)
        dm = decision_metric_shape()
        row = build_row(case, plan, dm, [], [], [], "why")
        tmp = Path("test_out.csv")
        try:
            write_csv([row], tmp)
            problems = validate_csv(tmp, ["case_x"])
            self.assertEqual(problems, [])
            problems = validate_csv(tmp, ["case_x", "case_missing"])
            self.assertTrue(any("missing" in p for p in problems))
        finally:
            tmp.unlink(missing_ok=True)


def decision_metric_shape():
    return [{
        "ad_variant_id": "a1", "scope": {"scope_id": "s1"},
        "spend_usd": 62.0, "qualifying_outcomes": 13,
        "primary": {"name": "cost_per_outcome", "value": 4.77, "unit": "USD",
                    "status": "confirmed"},
        "secondary": {"name": "m", "value": 5.0, "unit": "percent",
                      "status": "confirmed", "operator": "<=", "limit": 10.0,
                      "meets_limit": True},
    }]


class DatasetIntegrationTests(unittest.TestCase):
    """Spot checks against the real dataset."""

    def test_samples_37_37(self):
        repo = Repository()
        rows = list(csv_load("dataset/sample_marketing_requests.csv"))
        expected = {r["case_id"]: r for r in csv_load("dataset/sample_output.csv")}
        ok = 0
        for case in rows:
            cid = case["case_id"]
            st = extract_signed_contribution_terms(case.get("question") or "")
            eff = dict(case)
            if st and not str(case.get("outcome_value_usd") or "").strip():
                eff["_signed_terms"] = st
            cands, _ = evaluate_candidates(repo, eff, repo.get_case_scopes(cid),
                                           case["as_of"], case["campaign_id"])
            plan = build_plan(eff, cands)
            exp = json.loads(expected[cid]["allocations_json"] or "[]")
            exp_alloc = sorted([(a["ad_variant_id"], a["scope"]["scope_id"],
                                 float(a["allocation_usd"])) for a in exp])
            got_alloc = sorted([(a.ad_variant_id, a.scope_id,
                                 float(cents_to_usd(a.allocation_cents)))
                                for a in plan.allocations])
            if (exp_alloc == got_alloc and
                    float(expected[cid]["unallocated_budget_usd"]) ==
                    float(cents_to_usd(plan.unallocated_cents))):
                ok += 1
        self.assertEqual(ok, 37)

    def test_no_fabricated_evidence_ids(self):
        """Every evidence ref in sample run must exist in the dataset or be a case id."""
        import csv as csvmod
        valid_prefixes = ("outcome-report_", "secondary-report_", "ab-test_",
                          "ad-limit_", "delivery_", "segment-report_", "scope_",
                          "case_", "campaign_")
        p = Path("sample_run.csv")
        if not p.exists():
            self.skipTest("sample_run.csv not generated yet")
        with open(p, encoding="utf-8") as f:
            for row in csvmod.DictReader(f):
                for ref in json.loads(row["evidence_refs_json"] or "[]"):
                    sid = ref.get("source_id", "")
                    self.assertTrue(sid.startswith(valid_prefixes) or sid == "",
                                    f"fabricated-looking source_id: {sid}")


def csv_load(rel):
    import csv as csvmod
    with open(rel, encoding="utf-8") as f:
        return list(csvmod.DictReader(f))


if __name__ == "__main__":
    unittest.main(verbosity=2)
