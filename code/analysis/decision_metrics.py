"""Serialize decision_metrics_json rows matching the sample's exact shape."""
from __future__ import annotations

from code.analysis.allocation import Candidate
from code.analysis.metrics import cents_to_usd
from code.analysis.evidence_status import CONFIRMED


def decision_metric_rows(case: dict, candidates: list[Candidate]) -> list[dict]:
    """One record per (ad, scope) that affects the decision.

    Shape (validated against samples):
      {ad_variant_id, scope:{scope_id}, [spend_usd, qualifying_outcomes],
       primary:{name,value,unit,status},
       secondary:{name,value,unit,status,operator,limit,meets_limit}}
    """
    objective = case.get("objective") or "cost_per_outcome"
    rows: list[dict] = []
    for c in candidates:
        m = c.metrics
        if objective == "cost_per_outcome":
            primary = {
                "name": "cost_per_outcome",
                "value": m.cost_per_outcome,
                "unit": "USD",
                "status": m.cost_per_outcome_status,
            }
        elif objective == "max_confirmed_outcomes":
            q = m.qualifying_outcomes
            primary = {
                "name": "max_confirmed_outcomes",
                "value": q.value if q else None,
                "unit": "count",
                "status": q.status if q else "unavailable",
            }
        else:
            primary = {
                "name": "net_value",
                "value": m.net_value,
                "unit": "USD",
                "status": m.net_value_status or "unavailable",
            }
        row: dict = {
            "ad_variant_id": m.ad_id,
            "scope": {"scope_id": m.scope_id},
            "spend_usd": cents_to_usd(m.observed_spend_cents),
            "qualifying_outcomes": m.qualifying_outcomes.value if m.qualifying_outcomes else None,
            "primary": primary,
        }
        s = m.secondary
        sec = {
            "name": case.get("secondary_metric"),
            "value": s.value if s else None,
            "unit": "percent",
            "status": s.status if s else "unavailable",
            "operator": case.get("secondary_operator"),
            "limit": float(case["secondary_limit_pct"]) if case.get("secondary_limit_pct") not in (None, "") else None,
            "meets_limit": m.meets_limit,
        }
        if s and s.numerator is not None and s.denominator is not None:
            # Include underlying counts (samples include them when present)
            sec["numerator"] = s.numerator
            sec["denominator"] = s.denominator
        row["secondary"] = sec
        rows.append(row)
    return rows
