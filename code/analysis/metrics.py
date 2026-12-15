"""Metric calculation engine — deterministic Python arithmetic.

Currency-safe: integer cents internally. The LLM never performs
authoritative arithmetic.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP, ROUND_HALF_EVEN
from dataclasses import dataclass

from code.analysis.evidence_status import (
    OutcomeValue, RateValue, CONFIRMED, check_limit,
)


def to_cents(x: float | int | Decimal | None) -> int | None:
    if x is None:
        return None
    try:
        d = Decimal(str(x))
    except Exception:
        return None
    if not d.is_finite():
        return None
    return int((d * 100).to_integral_value(rounding=ROUND_HALF_UP))


def to_number(x) -> Decimal | None:
    """Coerce CSV strings/NaN/None to a finite Decimal, else None."""
    if x is None:
        return None
    try:
        d = Decimal(str(x))
    except Exception:
        return None
    return d if d.is_finite() else None


def cents_to_usd(c: int | None) -> float | None:
    if c is None:
        return None
    return float(Decimal(c) / 100)


@dataclass
class CandidateMetrics:
    """Metrics for one (ad_id, scope_id) candidate."""
    ad_id: str
    scope_id: str
    # primary
    qualifying_outcomes: OutcomeValue | None = None
    observed_spend_cents: int = 0
    cost_per_outcome: float | None = None      # USD
    cost_per_outcome_status: str = "unavailable"
    cost_per_outcome_source_ids: list[str] | None = None
    # secondary
    secondary: RateValue | None = None
    meets_limit: bool | None = None
    # net value
    net_value: float | None = None
    net_value_per_dollar: float | None = None
    net_value_status: str | None = None

    def cost_per_outcome_evidence(self) -> list[str]:
        ids: list[str] = []
        if self.qualifying_outcomes:
            ids += self.qualifying_outcomes.source_ids
        if self.cost_per_outcome_source_ids:
            ids += self.cost_per_outcome_source_ids
        return ids


def compute_cost_per_outcome(
    outcomes: OutcomeValue,
    spend_cents: int,
) -> tuple[float | None, str]:
    """cost per qualifying outcome = spend / confirmed qualifying outcomes.

    - outcomes None (never reported) -> unavailable, not zero.
    - outcomes 0 (measured zero) -> unavailable (division undefined), value None.
    - outcomes pending -> pending (no confirmed cost claim).
    - negative/zero spend with positive outcomes -> unavailable.
    """
    if outcomes.value is None or outcomes.status != CONFIRMED:
        return None, outcomes.status
    if outcomes.value == 0:
        return None, "unavailable"
    if spend_cents <= 0:
        return None, "unavailable"
    return float((Decimal(spend_cents) / Decimal(outcomes.value) / 100).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_EVEN)), CONFIRMED


def compute_net_value(
    outcomes: OutcomeValue,
    outcome_value_usd: float | None,
    incentive_cost_usd: float | None,
    signed_contribution: bool = False,
    spend_cents: int = 0,
    subtract_spend: bool = False,
) -> tuple[float | None, float | None, str]:
    """Request-specific net-value formulas.

    Validated against worked examples case_12 / case_27:
      net = unit_value * confirmed_outcomes - observed_spend (when
      subtract_spend, the "contribution per dollar of observed ad spend"
      mode); otherwise net = unit_value * confirmed_outcomes.

    signed_contribution=True: the per-outcome amount already nets returns
      and incentive credits -> do NOT subtract incentive again (no double
      subtraction).
    Returns (net_total, net_per_dollar, status). net_per_dollar divides by
    observed spend when spend > 0.
    """
    val = to_number(outcome_value_usd)
    if val is None:
        return None, None, "unavailable"
    if outcomes.value is None:
        return None, None, outcomes.status
    if outcomes.value == 0:
        return 0.0, None, outcomes.status  # measured zero: zero contribution
    if outcomes.status != CONFIRMED:
        return None, None, outcomes.status

    unit = val
    if not signed_contribution:
        inc = to_number(incentive_cost_usd)
        if inc is not None:
            unit -= inc
    total = unit * Decimal(outcomes.value)
    if subtract_spend:
        total -= Decimal(spend_cents) / 100

    per_dollar = None
    if spend_cents > 0:
        per_dollar = float((total / (Decimal(spend_cents) / 100)).quantize(Decimal("0.0001")))
    return float(total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)), per_dollar, CONFIRMED


def projected_outcomes(
    historical_outcomes: OutcomeValue,
    historical_spend_cents: int,
    planned_spend_cents: int,
) -> OutcomeValue:
    """Historical-rate projection. Always status=projected. Floor rounding
    per challenge convention for count projections."""
    if historical_outcomes.value is None or historical_spend_cents <= 0 or planned_spend_cents < 0:
        return OutcomeValue(None, "unavailable", [], event=historical_outcomes.event)
    rate = Decimal(historical_outcomes.value) / Decimal(historical_spend_cents)
    projected = int((rate * Decimal(planned_spend_cents)).to_integral_value(rounding=ROUND_FLOOR))
    return OutcomeValue(projected, "projected", list(historical_outcomes.source_ids),
                        event=historical_outcomes.event,
                        note="projected from historical rate, floored")


def evaluate_secondary(
    secondary: RateValue | None,
    operator: str | None,
    limit: float | None,
) -> bool | None:
    if secondary is None or operator is None or limit is None or limit == "":
        return None
    return check_limit(secondary, operator, float(limit))
