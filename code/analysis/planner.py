"""Allocation planner — deterministic decision from evaluated candidates.

Validated rules (derived from worked examples):
  - Only bookable candidates (eligible scope) may be funded.
  - Secondary-limit failure disqualifies a candidate even if cheapest.
  - meets_limit None (pending/unavailable secondary evidence) -> NOT fundable;
    such budget stays unallocated (validated on case_01: Seattle text ad's
    uninstall report settles after the cutoff -> $15 left unallocated).
  - Objective decides ranking: cost_per_outcome (cheapest confirmed),
    max_confirmed_outcomes (most confirmed), net_value (highest net value).
  - Scope cap (case_scopes.max_spend_usd) is SHARED across all ads in that
    scope; ad caps (ad_limits) are per (scope, ad). Capacity is consumed as
    allocations are placed (validated on case_02/case_03).
  - Unallocated = budget - sum(allocations). Test costs never deducted.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from code.analysis.allocation import Candidate
from code.analysis.metrics import cents_to_usd, to_cents
from code.analysis.evidence_status import CONFIRMED, PENDING, UNAVAILABLE


@dataclass
class Allocation:
    ad_variant_id: str
    scope_id: str
    allocation_cents: int
    reason: str

    def to_dict(self) -> dict:
        return {
            "ad_variant_id": self.ad_variant_id,
            "scope": {"scope_id": self.scope_id},
            "allocation_usd": cents_to_usd(self.allocation_cents),
        }


@dataclass
class Plan:
    case_id: str
    allocations: list[Allocation] = field(default_factory=list)
    unallocated_cents: int = 0
    rejected: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "allocations": [a.to_dict() for a in self.allocations],
            "unallocated_budget_usd": cents_to_usd(self.unallocated_cents),
            "rejected": self.rejected,
            "notes": self.notes,
        }


def _primary_sort_key(c: Candidate, objective: str):
    m = c.metrics
    if objective == "max_confirmed_outcomes":
        v = m.qualifying_outcomes.value if m.qualifying_outcomes and m.qualifying_outcomes.value is not None else -1
        confirmed = bool(m.qualifying_outcomes and m.qualifying_outcomes.status == CONFIRMED)
        return (0 if confirmed else 1, -v)
    if objective == "net_value":
        # Validated on case_12: rank by net contribution per dollar of
        # observed ad spend, not total net value.
        v = m.net_value_per_dollar if m.net_value_per_dollar is not None else float("-inf")
        return (0 if m.net_value_status == CONFIRMED else 1, -v)
    v = m.cost_per_outcome if m.cost_per_outcome is not None else float("inf")
    return (0 if m.cost_per_outcome_status == CONFIRMED else 1, v)


def build_plan(
    case: dict,
    candidates: list[Candidate],
) -> Plan:
    case_id = case["case_id"]
    budget_cents = to_cents(case.get("budget_usd")) or 0
    objective = case.get("objective") or "cost_per_outcome"
    plan = Plan(case_id=case_id)

    bookable: list[Candidate] = []
    for c in candidates:
        m = c.metrics
        if c.is_peer:
            plan.rejected.append({
                "ad_variant_id": m.ad_id, "scope_id": m.scope_id,
                "category": "peer_ad",
                "detail": "peer ads are benchmarks, not funding targets",
            })
            continue
        ml = m.meets_limit
        if ml is False:
            plan.rejected.append({
                "ad_variant_id": m.ad_id, "scope_id": m.scope_id,
                "category": "secondary_limit_failure",
                "detail": f"{m.secondary.value if m.secondary else None}% vs {case.get('secondary_operator')}{case.get('secondary_limit_pct')}",
            })
            continue
        if ml is None:
            sec_status = m.secondary.status if m.secondary else UNAVAILABLE
            plan.rejected.append({
                "ad_variant_id": m.ad_id, "scope_id": m.scope_id,
                "category": "secondary_limit_unverified",
                "detail": f"secondary evidence {sec_status} at cutoff; cannot claim a pass",
            })
            continue
        if objective == "cost_per_outcome" and (
            m.cost_per_outcome is None or m.cost_per_outcome_status != CONFIRMED
        ):
            plan.rejected.append({
                "ad_variant_id": m.ad_id, "scope_id": m.scope_id,
                "category": "evidence_pending",
                "detail": f"cost not confirmed at cutoff (outcomes status "
                          f"{m.qualifying_outcomes.status if m.qualifying_outcomes else 'none'})",
            })
            continue
        if objective == "net_value" and (m.net_value is None or m.net_value_status != CONFIRMED):
            plan.rejected.append({
                "ad_variant_id": m.ad_id, "scope_id": m.scope_id,
                "category": "evidence_pending",
                "detail": f"net value not confirmed (status {m.net_value_status})",
            })
            continue
        if objective == "max_confirmed_outcomes" and (
            not m.qualifying_outcomes or m.qualifying_outcomes.status != CONFIRMED
            or m.qualifying_outcomes.value is None
        ):
            plan.rejected.append({
                "ad_variant_id": m.ad_id, "scope_id": m.scope_id,
                "category": "evidence_pending",
                "detail": "confirmed outcomes not established at cutoff",
            })
            continue
        bookable.append(c)

    bookable.sort(key=lambda c: _primary_sort_key(c, objective))

    remaining = budget_cents
    # scope cap None = no published cap (not enforced); a real $0 cap from
    # the source IS enforced (e.g. "the Twin Cities buy has ended").
    scope_remaining: dict[str, int | None] = {}
    for c in candidates:
        if c.metrics.scope_id not in scope_remaining:
            scope_remaining[c.metrics.scope_id] = c.scope_cap_cents

    for c in bookable:
        m = c.metrics
        if remaining <= 0:
            plan.rejected.append({
                "ad_variant_id": m.ad_id, "scope_id": m.scope_id,
                "category": "budget_exhausted", "detail": "no budget remaining",
            })
            continue
        scope_left = scope_remaining.get(m.scope_id)
        if scope_left is not None and scope_left <= 0:
            plan.rejected.append({
                "ad_variant_id": m.ad_id, "scope_id": m.scope_id,
                "category": "capacity_restricted",
                "detail": "scope cap already consumed by an earlier allocation",
            })
            continue
        caps = [remaining]
        if scope_left is not None:
            caps.append(scope_left)
        if c.ad_cap_cents is not None:
            caps.append(c.ad_cap_cents)
        feasible = max(0, min(caps))
        if feasible <= 0:
            plan.rejected.append({
                "ad_variant_id": m.ad_id, "scope_id": m.scope_id,
                "category": "capacity_restricted", "detail": "caps leave no room",
            })
            continue
        plan.allocations.append(Allocation(
            ad_variant_id=m.ad_id,
            scope_id=m.scope_id,
            allocation_cents=feasible,
            reason=_allocation_reason(c, objective),
        ))
        remaining -= feasible
        if scope_left is not None:
            scope_remaining[m.scope_id] = scope_left - feasible

    plan.unallocated_cents = remaining
    return plan


def _allocation_reason(c: Candidate, objective: str) -> str:
    m = c.metrics
    if objective == "max_confirmed_outcomes":
        return f"{m.qualifying_outcomes.value} confirmed {m.qualifying_outcomes.event}"
    if objective == "net_value":
        return f"net value {m.net_value} confirmed"
    return f"cost per outcome {m.cost_per_outcome} confirmed"


def check_budget_invariant(plan: Plan, budget_cents: int) -> bool:
    total = sum(a.allocation_cents for a in plan.allocations) + plan.unallocated_cents
    return total == budget_cents
