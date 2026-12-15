"""Shared cutoff / settlement / evidence-status policy.

One policy used consistently across all tools:
  - A report published after `as_of` is invisible (never used).
  - A report whose outcome settles after `as_of` is PENDING, not confirmed.
  - NULL count is not zero; a measured zero stays numeric zero.
  - A missing report is not a measured zero.
  - A zero denominator makes a rate unavailable.
  - Partial measurement windows are preserved, not extrapolated silently.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Exact challenge status vocabulary
CONFIRMED = "confirmed"
PENDING = "pending"
UNAVAILABLE = "unavailable"
PARTIAL_WINDOW = "partial_window"
PROJECTED = "projected"


def _date(s: Any) -> str | None:
    if s is None or s == "" or (isinstance(s, float) and s != s):
        return None
    return str(s)[:10]


def visible_report(report: dict, as_of: str) -> bool:
    """Report must have been published on or before the cutoff."""
    rep = _date(report.get("reported_on"))
    return rep is not None and rep <= as_of


def settlement_status(report: dict, as_of: str) -> str:
    """confirmed vs pending from settles_on. No settles_on -> treat reported
    value as final snapshot of that report (challenge secondary reports often
    omit settlement; do not invent one)."""
    settles = _date(report.get("settles_on"))
    if settles and settles > as_of:
        return PENDING
    return CONFIRMED


@dataclass
class OutcomeValue:
    """An outcome count with its evidence status."""
    value: int | None
    status: str
    source_ids: list[str]
    event: str | None = None
    measurement_definition: str | None = None
    note: str | None = None

    def to_dict(self) -> dict:
        return {
            "value": self.value,
            "status": self.status,
            "source_ids": self.source_ids,
            "event": self.event,
            "measurement_definition": self.measurement_definition,
            "note": self.note,
        }


def select_outcome(
    reports: list[dict],
    as_of: str,
    event: str,
    stage: str | None = "outcome",
) -> OutcomeValue:
    """Pick the correct outcome snapshot for (delivery, event).

    Semantics:
      - Only reports with reported_on <= as_of are visible.
      - event must match exactly (no funnel-stage substitution).
      - When several visible snapshots exist for the same event, use the
        latest reported_on (superseding snapshot), NOT their sum.
      - Latest visible snapshot with settles_on > as_of -> pending (its
        count may still grow; keep the count but status pending).
      - count NULL -> value None with that snapshot's status (never 0).
      - No visible report -> status unavailable.
    """
    stage_pool = [r for r in reports if r.get("event") == event]
    if stage is not None:
        stage_pool = [r for r in stage_pool if (r.get("stage") or "") == stage]
    visible = [r for r in stage_pool if visible_report(r, as_of)]

    if not visible:
        return OutcomeValue(
            value=None,
            status=UNAVAILABLE,
            source_ids=[],
            event=event,
            note="no visible report for event" if stage_pool else "event not reported",
        )

    visible = sorted(visible, key=lambda r: (str(r.get("reported_on")), str(r.get("report_id"))))
    latest = visible[-1]
    status = settlement_status(latest, as_of)
    count = latest.get("count")
    note = None
    if len(visible) > 1:
        superseded = [str(r["report_id"]) for r in visible[:-1]]
        note = f"supersedes {','.join(superseded)}"

    return OutcomeValue(
        value=count,  # None stays None (never coerced to 0)
        status=status,
        source_ids=[str(latest["report_id"])],
        event=event,
        measurement_definition=latest.get("measurement_definition"),
        note=note,
    )


@dataclass
class RateValue:
    numerator: int | None
    denominator: int | None
    value: float | None  # percent
    status: str
    source_ids: list[str]
    metric: str | None = None
    window_days: int | None = None
    note: str | None = None

    def to_dict(self) -> dict:
        return {
            "numerator": self.numerator,
            "denominator": self.denominator,
            "value": self.value,
            "status": self.status,
            "source_ids": self.source_ids,
            "metric": self.metric,
            "window_days": self.window_days,
            "note": self.note,
        }


def select_secondary_rate(
    reports: list[dict],
    as_of: str,
    metric: str,
    prefer_latest: bool = True,
) -> RateValue:
    """Pick the correct secondary-metric snapshot.

      - Only visible (reported_on <= as_of) reports for the metric.
      - numerator or denominator NULL -> value None, status per settlement.
      - denominator == 0 -> unavailable (rate undefined).
      - multiple visible snapshots -> latest reported_on supersedes; if the
        latest is pending (settles_on > as_of), status pending with that
        snapshot's counts.
    """
    pool = [r for r in reports if (r.get("metric") or "") == metric and visible_report(r, as_of)]
    if not pool:
        return RateValue(None, None, None, UNAVAILABLE, [], metric=metric, note="no visible report")

    pool = sorted(pool, key=lambda r: (str(r.get("reported_on")), str(r.get("report_id"))))
    latest = pool[-1]
    status = settlement_status(latest, as_of)
    num = latest.get("numerator")
    den = latest.get("denominator")
    note = None
    if len(pool) > 1:
        note = f"supersedes {','.join(str(r['report_id']) for r in pool[:-1])}"

    if num is None or den is None:
        return RateValue(num, den, None, status, [str(latest["report_id"])],
                         metric=metric, window_days=latest.get("window_days"), note=note)
    if den == 0:
        return RateValue(num, den, None, UNAVAILABLE, [str(latest["report_id"])],
                         metric=metric, window_days=latest.get("window_days"),
                         note=(note + "; " if note else "") + "zero denominator")

    return RateValue(num, den, round(num / den * 100, 2), status, [str(latest["report_id"])],
                     metric=metric, window_days=latest.get("window_days"), note=note)


def aggregate_rates(reports: list[dict], as_of: str, metric: str) -> RateValue:
    """Pool rate across deliveries ONLY when caller has verified the
    cohorts are comparable and disjoint (assignment roster evidence).
    Weighted by denominator. All-or-nothing: any pending/NULL member makes
    the pooled value pending/NULL respectively."""
    visible = [r for r in reports if (r.get("metric") or "") == metric and visible_report(r, as_of)]
    if not visible:
        return RateValue(None, None, None, UNAVAILABLE, [], metric=metric)
    num_total = 0
    den_total = 0
    ids: list[str] = []
    status = CONFIRMED
    for r in visible:
        n, d = r.get("numerator"), r.get("denominator")
        if n is None or d is None:
            return RateValue(None, None, None, status if status != CONFIRMED else PENDING,
                             [str(r["report_id"])], metric=metric,
                             note="null member prevents pooling")
        if d == 0:
            continue
        st = settlement_status(r, as_of)
        if st == PENDING:
            status = PENDING
        num_total += n
        den_total += d
        ids.append(str(r["report_id"]))
    if den_total == 0:
        return RateValue(None, 0, None, UNAVAILABLE, ids, metric=metric, note="zero pooled denominator")
    return RateValue(num_total, den_total, round(num_total / den_total * 100, 2), status, ids,
                     metric=metric)


def check_limit(rate: RateValue, operator: str, limit: float) -> bool | None:
    """meets_limit: True/False/None. None when value unavailable or pending."""
    if rate.value is None or rate.status == PENDING:
        return None
    if operator == "<=":
        return rate.value <= limit
    if operator == ">=":
        return rate.value >= limit
    raise ValueError(f"unsupported operator: {operator!r}")
