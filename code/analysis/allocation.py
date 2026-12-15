"""Deterministic candidate evaluation and allocation.

Builds candidate metrics for every (ad, scope) pair of a case, enforcing:
  - scope eligibility (case_scopes.eligible)
  - scope spend cap (case_scopes.max_spend_usd)
  - ad-specific caps and remaining capacity (ad_limits) with effective dates
  - reporting cutoff (as_of) on all evidence
  - secondary metric limits (operator + limit from request)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from code.data.repository import Repository
from code.analysis.evidence_status import (
    OutcomeValue, RateValue, select_outcome, select_secondary_rate,
    settlement_status, visible_report, CONFIRMED, PENDING, UNAVAILABLE,
)
from code.analysis.metrics import (
    CandidateMetrics, compute_cost_per_outcome, compute_net_value,
    evaluate_secondary, to_cents, cents_to_usd,
)


@dataclass
class Candidate:
    metrics: CandidateMetrics
    eligible: bool
    ineligibility_reasons: list[str] = field(default_factory=list)
    scope_cap_cents: int | None = None
    ad_cap_cents: int | None = None
    ad_limit_reasons: list[str] = field(default_factory=list)
    delivery_ids: list[str] = field(default_factory=list)
    is_peer: bool = False

    @property
    def bookable(self) -> bool:
        return self.eligible and not self.ineligibility_reasons

    def max_feasible_cents(self, budget_left_cents: int) -> int:
        """Largest bookable amount for this candidate right now."""
        if not self.bookable:
            return 0
        caps = [budget_left_cents]
        if self.scope_cap_cents is not None:
            caps.append(self.scope_cap_cents)
        if self.ad_cap_cents is not None:
            caps.append(self.ad_cap_cents)
        return max(0, min(caps))


def evaluate_candidates(
    repo: Repository,
    case: dict,
    scopes: list[dict],
    as_of: str,
    campaign_id: str,
) -> tuple[list[Candidate], list[dict]]:
    """Compute metrics for each (ad, scope) candidate pair.

    Returns (candidates, deliveries_used) where deliveries_used carries
    every delivery record consulted (for evidence packets).
    """
    success_event = case.get("success_event")
    operator = case.get("secondary_operator")
    limit = case.get("secondary_limit_pct")

    ads = repo.get_ads(campaign_id)
    ads_by_id = {a["ad_id"]: a for a in ads}
    peer_ads = [a for a in ads if (a.get("ad_source") or "") != "campaign"]
    client_ads = [a for a in ads if (a.get("ad_source") or "") == "campaign"]

    scope_ids = [s["scope_id"] for s in scopes]
    deliveries = repo.get_deliveries_for_scopes(scope_ids)
    delivery_ids = [d["delivery_id"] for d in deliveries]
    outcomes_raw = repo.get_outcomes_for_deliveries(delivery_ids)
    secondary_raw = repo.get_secondary_for_deliveries(delivery_ids)
    limits_raw = repo.get_ad_limits(scope_ids)

    limits_by_key: dict[tuple[str, str], list[dict]] = {}
    for lim in limits_raw:
        # Only limits effective and reported by the cutoff are applicable.
        eff = str(lim.get("effective_on") or "")[:10]
        rep = str(lim.get("reported_on") or "")[:10]
        if rep and rep > as_of:
            continue
        if eff and eff > as_of:
            continue
        limits_by_key.setdefault((lim["scope_id"], lim["ad_id"]), []).append(lim)

    outcomes_by_delivery: dict[str, list[dict]] = {}
    for r in outcomes_raw:
        outcomes_by_delivery.setdefault(r["delivery_id"], []).append(r)
    secondary_by_delivery: dict[str, list[dict]] = {}
    for r in secondary_raw:
        secondary_by_delivery.setdefault(r["delivery_id"], []).append(r)

    candidates: list[Candidate] = []
    seen_pairs: set[tuple[str, str]] = set()

    for scope in scopes:
        if not scope.get("eligible"):
            continue  # ineligible scopes never produce candidates
        scope_cap = to_cents(scope.get("max_spend_usd"))
        # None = no published cap (distinguished from a real $0 cap).
        scope_deliveries = [d for d in deliveries if d["scope_id"] == scope["scope_id"]]

        # group deliveries by ad within this scope
        by_ad: dict[str, list[dict]] = {}
        for d in scope_deliveries:
            by_ad.setdefault(d["ad_id"], []).append(d)

        for ad_id, ad_deliveries in by_ad.items():
            if (ad_id, scope["scope_id"]) in seen_pairs:
                continue
            seen_pairs.add((ad_id, scope["scope_id"]))
            ad = ads_by_id.get(ad_id)
            is_peer = ad is not None and (ad.get("ad_source") or "") != "campaign"

            spend_cents = sum(to_cents(d.get("spend_usd")) or 0 for d in ad_deliveries)
            d_ids = [d["delivery_id"] for d in ad_deliveries]

            # Primary: qualifying outcomes for the request's exact success event.
            # Aggregate across deliveries of the same ad+scope: justified when
            # each delivery carries its own outcome report of the same event
            # (independent cohorts by delivery segment). Pending members make
            # the aggregate pending.
            per_delivery = [
                select_outcome(outcomes_by_delivery.get(did, []), as_of, success_event)
                for did in d_ids
            ]
            outcomes = _aggregate_outcomes(per_delivery, success_event)

            secondary = _pool_secondary(
                [secondary_by_delivery.get(did, []) for did in d_ids], as_of,
                case.get("secondary_metric"))

            cm = CandidateMetrics(
                ad_id=ad_id,
                scope_id=scope["scope_id"],
                qualifying_outcomes=outcomes,
                observed_spend_cents=spend_cents,
            )
            cpo, cpo_status = compute_cost_per_outcome(outcomes, spend_cents)
            cm.cost_per_outcome = cpo
            cm.cost_per_outcome_status = cpo_status
            cm.cost_per_outcome_source_ids = list(outcomes.source_ids)

            cm.secondary = secondary
            cm.meets_limit = evaluate_secondary(secondary, operator, limit)

            if case.get("objective") == "net_value":
                # Per-ad signed contribution terms from the question take
                # precedence; they already net returns and credits (no
                # double subtraction). Otherwise use the structured
                # outcome_value_usd with observed-spend subtraction.
                signed_terms = case.get("_signed_terms") or {}
                if cm.ad_id in signed_terms:
                    nv, nv_pd, nv_status = compute_net_value(
                        outcomes,
                        signed_terms[cm.ad_id],
                        None,
                        signed_contribution=True,  # already net of returns/credits
                        spend_cents=spend_cents,
                        subtract_spend=True,
                    )
                else:
                    nv, nv_pd, nv_status = compute_net_value(
                        outcomes,
                        case.get("outcome_value_usd"),
                        case.get("incentive_cost_usd"),
                        signed_contribution=False,
                        spend_cents=spend_cents,
                        subtract_spend=True,
                    )
                cm.net_value = nv
                cm.net_value_per_dollar = nv_pd
                cm.net_value_status = nv_status

            cand = Candidate(metrics=cm, eligible=True, scope_cap_cents=scope_cap,
                             delivery_ids=d_ids, is_peer=is_peer)

            # ad-specific limits (may overrule everything else)
            for lim in limits_by_key.get((scope["scope_id"], ad_id), []):
                reason = lim.get("reason") or ""
                cand.ad_limit_reasons.append(reason)
                ms = to_cents(lim.get("max_spend_usd"))
                if ms is not None:
                    cand.ad_cap_cents = ms if cand.ad_cap_cents is None else min(cand.ad_cap_cents, ms)
                rc = lim.get("remaining_capacity")
                if rc is not None:
                    # unit ambiguous: treat as USD cents only if plausibly large;
                    # challenge says preserve original unit — record as constraint
                    cand.ad_limit_reasons.append(
                        f"remaining_capacity={rc} (unit not established from source)")

            candidates.append(cand)

    return candidates, deliveries


def _aggregate_outcomes(parts: list[OutcomeValue], event: str | None) -> OutcomeValue:
    """Sum outcome counts across deliveries when every member is confirmed;
    any pending member -> pending aggregate; any unavailable member with a
    value of None in others -> aggregate is None/unavailable unless a member
    measured a value. All-or-nothing by design (no partial confirmation)."""
    if not parts:
        return OutcomeValue(None, UNAVAILABLE, [], event=event, note="no outcome reports")
    values = [p.value for p in parts]
    ids: list[str] = []
    for p in parts:
        ids += p.source_ids
    if all(v == 0 for v in values):
        return OutcomeValue(0, CONFIRMED, ids, event=event,
                            note="all deliveries measured zero")
    if any(v is None for v in values):
        # mixed measured-zero and missing -> missing member blocks confirmation
        if any(v is not None and v > 0 for v in values):
            return OutcomeValue(None, PENDING, ids, event=event,
                                note="some deliveries unreported; sum withheld")
        return OutcomeValue(None, UNAVAILABLE, ids, event=event)
    statuses = [p.status for p in parts]
    if any(s == PENDING for s in statuses):
        return OutcomeValue(sum(v for v in values if v is not None), PENDING, ids, event=event,
                            note="pending member(s) in aggregate")
    if any(s != CONFIRMED for s in statuses):
        return OutcomeValue(None, statuses[0] if len(set(statuses)) == 1 else UNAVAILABLE, ids,
                            event=event)
    return OutcomeValue(sum(values), CONFIRMED, ids, event=event)


def _pool_secondary(
    per_delivery: list[list[dict]], as_of: str, metric: str | None
) -> RateValue | None:
    """Pool secondary rate across deliveries of the same ad+scope via
    weighted numerator/denominator. Pending members -> pending. Null members
    block the pool (no silent partial pass)."""
    if not metric:
        return None
    flat: list[dict] = []
    for reports in per_delivery:
        # latest visible snapshot per delivery
        vis = [r for r in reports if (r.get("metric") or "") == metric and visible_report(r, as_of)]
        if not vis:
            return RateValue(None, None, None, UNAVAILABLE, [], metric=metric,
                             note="a delivery has no secondary report")
        vis = sorted(vis, key=lambda r: (str(r.get("reported_on")), str(r.get("report_id"))))
        flat.append(vis[-1])
    num_total = 0
    den_total = 0
    ids: list[str] = []
    status = CONFIRMED
    for r in flat:
        n, d = r.get("numerator"), r.get("denominator")
        if n is None or d is None:
            st = settlement_status(r, as_of)
            return RateValue(n, d, None, st, [str(r["report_id"])], metric=metric,
                             note="null member prevents pooling")
        if settlement_status(r, as_of) == PENDING:
            status = PENDING
        if d:
            num_total += n
            den_total += d
        ids.append(str(r["report_id"]))
    if den_total == 0:
        return RateValue(0, 0, None, UNAVAILABLE, ids, metric=metric, note="zero pooled denominator")
    return RateValue(num_total, den_total, round(num_total / den_total * 100, 2), status, ids,
                     metric=metric)
