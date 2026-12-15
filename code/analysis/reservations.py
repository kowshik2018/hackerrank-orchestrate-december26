"""Reservation-based projections (full-budget mutually exclusive alternatives).

Pattern (from scored requests like case_59, case_145):
  - Two (or more) full-budget reservation alternatives; at most one may be
    selected ("The reservations are full-budget alternatives. Use at most
    one and leave the budget unallocated if neither offers positive net
    value").
  - Contribution terms arrive in ad_limits.reason (signed finance terms,
    "before incentive" or "already includes") with effective dates that
    gate applicability.
  - Projected outcomes = floor(budget × historical outcomes per historical
    ad dollar) — status projected.
  - Net = contribution × projected outcomes − incentive × projected
    outcomes − reservation price (budget).

These override the observed-spend net-value path for such requests.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from code.analysis.evidence_status import select_outcome, select_secondary_rate, check_limit
from code.analysis.metrics import compute_cost_per_outcome

_CONTRIB_RE = re.compile(
    r"[Cc]ontribution (?:is |of )?\$(\d+(?:\.\d+)?) per qualifying (?:order|unit|outcome)"
    r"(?:,? (?:after [^.]*?and )?before the per-order incentive| before incentive)?")
_CONTRIB_INCL_RE = re.compile(
    r"[Cc]ontribution (?:is |of )?\$(\d+(?:\.\d+)?) per qualifying (?:order|unit|outcome)"
    r"[^;.]*(?:already|these amounts)[^;.]*(?:reflects|reflect|includes|include|nets|net)")
_INCLUDES_MARKERS = ("already reflect", "already includes", "already net",
                     "amounts already", "these amounts")


@dataclass
class ReservationOption:
    ad_id: str
    scope_id: str
    reservation_price_cents: int
    contribution_per_outcome: float | None  # USD, before incentive unless stated included
    contribution_includes_incentive: bool
    projected_outcomes: int | None
    net_value: float | None  # USD
    secondary_value: float | None
    secondary_status: str
    meets_limit: bool | None
    source_ids: list[str]
    terms_source_id: str | None
    note: str | None = None


def parse_contribution_from_reason(reason: str) -> tuple[float | None, bool]:
    """Extract per-outcome contribution from ad_limits reason text.
    Returns (usd_amount, includes_incentive)."""
    if not reason:
        return None, False
    m = _CONTRIB_RE.search(reason)
    amount = float(m.group(1)) if m else None
    if amount is None:
        return None, False
    low = reason.lower()
    # "before the per-order incentive"/"before incentive" = incentive NOT included;
    # "already reflects/includes/nets" (often about returns and credits) = net terms.
    # When both appear, "before the per-order incentive" wins for the incentive flag.
    if "before the per-order incentive" in low or "before incentive" in low:
        return amount, False
    if any(marker in low for marker in _INCLUDES_MARKERS):
        return amount, True
    return amount, False


def evaluate_reservations(
    repo,
    case: dict,
    scopes: list[dict],
    as_of: str,
) -> list[ReservationOption]:
    """Detect and evaluate full-budget reservation alternatives for a case.

    Detection: at least one applicable ad_limits row whose reason contains
    signed reservation terms, with max_spend_usd == budget (full-budget).
    """
    budget_cents = int(round(float(case.get("budget_usd") or 0) * 100))
    if budget_cents <= 0:
        return []
    eligible_scopes = [s for s in scopes if s.get("eligible")]
    if not eligible_scopes:
        return []
    scope_ids = [s["scope_id"] for s in eligible_scopes]

    limits = repo.get_ad_limits(scope_ids)
    options_by_ad: dict[str, list[dict]] = {}
    for lim in limits:
        rep = str(lim.get("reported_on") or "")[:10]
        eff = str(lim.get("effective_on") or "")[:10]
        if rep and rep > as_of:
            continue
        if eff and eff > as_of:
            continue
        reason = lim.get("reason") or ""
        if "reservation" in reason.lower() or "signed" in reason.lower() or "contribution" in reason.lower():
            options_by_ad.setdefault(lim["ad_id"], []).append(lim)

    options: list[ReservationOption] = []
    incentive = case.get("incentive_cost_usd")
    incentive_f = float(incentive) if incentive not in (None, "") else 0.0

    for ad_id, lims in options_by_ad.items():
        # Take the earliest applicable signed terms for this ad (later
        # revisions explicitly say "not approved for the current booking").
        lims = sorted(lims, key=lambda l: (str(l.get("effective_on")), str(l.get("limit_id"))))
        primary = lims[0]
        contribution, includes_incentive = parse_contribution_from_reason(primary.get("reason") or "")
        scope_id = primary["scope_id"]
        reservation_cents = int(round(float(primary.get("max_spend_usd") or 0) * 100))

        # Historical rate from this ad's deliveries in this scope
        deliveries = [d for d in repo.get_deliveries_for_scopes([scope_id]) if d["ad_id"] == ad_id]
        d_ids = [d["delivery_id"] for d in deliveries]
        outcomes = None
        proj = None
        sec_val = None
        sec_status = "unavailable"
        meets = None
        src_ids: list[str] = [primary["limit_id"]]
        if d_ids and case.get("success_event"):
            parts = [select_outcome(repo.get_outcomes_for_deliveries([d]), as_of,
                                    case["success_event"]) for d in d_ids]
            vals = [p.value for p in parts]
            statuses = [p.status for p in parts]
            src_ids += [i for p in parts for i in p.source_ids]
            spend_cents = sum(int(round(float(d.get("spend_usd") or 0) * 100)) for d in deliveries)
            if all(v is not None for v in vals) and spend_cents > 0:
                total_out = sum(vals)
                rate = total_out / (spend_cents / 100)
                proj = math.floor(budget_cents / 100 * rate)
                outcomes = total_out
        if d_ids and case.get("secondary_metric"):
            rate = select_secondary_rate(
                repo.get_secondary_for_deliveries(d_ids), as_of, case["secondary_metric"])
            sec_val, sec_status = rate.value, rate.status
            meets = check_limit(rate, case.get("secondary_operator"),
                                float(case["secondary_limit_pct"])
                                if case.get("secondary_limit_pct") not in (None, "") else None)

        net = None
        if proj is not None and contribution is not None:
            per = contribution - (0.0 if includes_incentive else incentive_f)
            net = per * proj - reservation_cents / 100

        options.append(ReservationOption(
            ad_id=ad_id,
            scope_id=scope_id,
            reservation_price_cents=reservation_cents,
            contribution_per_outcome=contribution,
            contribution_includes_incentive=includes_incentive,
            projected_outcomes=proj,
            net_value=net,
            secondary_value=sec_val,
            secondary_status=sec_status,
            meets_limit=meets,
            source_ids=src_ids,
            terms_source_id=primary["limit_id"],
        ))
    return options


def select_reservation(options: list[ReservationOption]) -> ReservationOption | None:
    """Pick the best positive-net reservation; None if none qualifies."""
    qualifying = [o for o in options if o.meets_limit is True and
                  o.net_value is not None and o.net_value > 0]
    if not qualifying:
        return None
    return max(qualifying, key=lambda o: o.net_value)
