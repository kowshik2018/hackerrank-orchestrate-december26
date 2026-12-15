"""A/B comparison reconstruction from ab_tests.sqlite.

Groups rows by comparison_id and arm_id. Arms span deliveries; pooling is
justified only when the assignment_method text evidences a mutually
exclusive roster. Element-specific causal claims only when the comparison
isolates that element.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from code.data.repository import Repository
from code.analysis.evidence_status import (
    select_outcome, select_secondary_rate, CONFIRMED, PENDING, UNAVAILABLE,
)
from code.analysis.metrics import compute_cost_per_outcome, to_cents


@dataclass
class ArmResult:
    arm_id: str
    delivery_ids: list[str]
    ad_ids: list[str]
    spend_cents: int
    outcomes: int | None
    outcome_status: str
    outcome_source_ids: list[str]
    secondary_value: float | None
    secondary_status: str
    secondary_source_ids: list[str]
    assignment_method: str
    changed_element: str
    held_fixed: str


@dataclass
class ComparisonAnalysis:
    comparison_id: str
    reported_on: str
    arms: list[ArmResult]
    multiple_elements_changed: bool
    varied_elements: list[str]
    isolated_element: str | None
    pooling_justified: bool
    pooling_note: str | None
    visible: bool  # reported_on <= as_of
    source_ids: list[str] = field(default_factory=list)


# CTA / copy markers indicating more than one element changed
_MULTI_ELEMENT_MARKERS = [
    "CTA changed", "The CTA changed", "cta changed",
    "button reads",  # appears when describing a different button in treatment
]


def analyze_comparison(repo: Repository, comparison_id: str, as_of: str,
                       success_event: str | None, secondary_metric: str | None) -> ComparisonAnalysis | None:
    rows = repo.query("ab_tests", "SELECT * FROM ab_tests WHERE comparison_id = ? ORDER BY arm_id, delivery_id",
                      (comparison_id,))
    if not rows:
        return None

    reported_on = str(rows[0].get("reported_on") or "")[:10]
    visible = bool(reported_on) and reported_on <= as_of

    arms: dict[str, list[dict]] = {}
    for r in rows:
        arms.setdefault(r["arm_id"], []).append(r)

    arm_results: list[ArmResult] = []
    for arm_id, arm_rows in sorted(arms.items()):
        d_ids = [r["delivery_id"] for r in arm_rows]
        deliveries = [repo.get_delivery(d) for d in d_ids]
        deliveries = [d for d in deliveries if d]
        spend_cents = sum(to_cents(d.get("spend_usd")) or 0 for d in deliveries)
        ad_ids = sorted({d["ad_id"] for d in deliveries})

        outcome_parts = [
            select_outcome(repo.get_outcomes_for_deliveries([d_id]), as_of, success_event)
            for d_id in d_ids
        ] if success_event else []
        if outcome_parts:
            vals = [p.value for p in outcome_parts]
            statuses = [p.status for p in outcome_parts]
            ids = [i for p in outcome_parts for i in p.source_ids]
            if any(v is None for v in vals):
                outcomes, ostatus = None, UNAVAILABLE
            elif any(s == PENDING for s in statuses):
                outcomes, ostatus = sum(vals), PENDING
            else:
                outcomes, ostatus = sum(vals), CONFIRMED
        else:
            outcomes, ostatus, ids = None, UNAVAILABLE, []

        sec_val, sec_status, sec_ids = None, UNAVAILABLE, []
        if secondary_metric:
            reports = repo.get_secondary_for_deliveries(d_ids)
            vis = [r for r in reports if (r.get("metric") or "") == secondary_metric
                   and str(r.get("reported_on") or "")[:10] <= as_of]
            if vis:
                n_total = sum(r.get("numerator") or 0 for r in vis if r.get("numerator") is not None)
                d_total = sum(r.get("denominator") or 0 for r in vis if r.get("denominator") is not None)
                sec_ids = [str(r["report_id"]) for r in vis]
                if any(r.get("numerator") is None or r.get("denominator") is None for r in vis):
                    sec_val, sec_status = None, PENDING
                elif d_total == 0:
                    sec_val, sec_status = None, UNAVAILABLE
                else:
                    # Pending only when a member's counts themselves settle
                    # after the cutoff (numerator/denominator still final
                    # counts for that delivery's review window).
                    pend = any(str(r.get("settles_on") or "z")[:10] > as_of and
                               (r.get("numerator") is None or r.get("denominator") is None)
                               for r in vis)
                    sec_val = round(n_total / d_total * 100, 2)
                    sec_status = PENDING if pend else CONFIRMED

        arm_results.append(ArmResult(
            arm_id=arm_id,
            delivery_ids=d_ids,
            ad_ids=ad_ids,
            spend_cents=spend_cents,
            outcomes=outcomes,
            outcome_status=ostatus,
            outcome_source_ids=ids,
            secondary_value=sec_val,
            secondary_status=sec_status,
            secondary_source_ids=sec_ids,
            assignment_method=" ".join(r.get("assignment_method") or "" for r in arm_rows),
            changed_element=" ".join(r.get("changed_element") or "" for r in arm_rows),
            held_fixed=" ".join(r.get("held_fixed") or "" for r in arm_rows),
        ))

    # Isolation analysis: did exactly one creative element change?
    control = next((a for a in arm_results if "control" in a.changed_element.lower()), arm_results[0] if arm_results else None)
    treatment = next((a for a in arm_results if a is not control and "treatment" in a.changed_element.lower()),
                     next((a for a in arm_results if a is not control), None))
    multiple = False
    varied: list[str] = []
    if control and treatment:
        te = treatment.changed_element.lower()
        ce = control.changed_element.lower()
        cta_changed = "the cta changed" in te or "cta changed" in te
        # "caption opens with ..." is shared context quoted for both arms;
        # only an *added* opening line means the copy itself changed.
        copy_changed = "opening line" in te or 'adds "' in te or "adds “" in te
        media_changed = "attachment changed" in te or "media" in te or "image changed" in te or "presentation" in te
        lang_changed = "language" in te or "marathi" in te or "telugu" in te or "spanish" in te
        if cta_changed:
            varied.append("CTA")
        if copy_changed:
            varied.append("ad copy opening")
        if media_changed:
            varied.append("media/attachment")
        if lang_changed:
            varied.append("ad copy language")
        multiple = len(varied) > 1

    # Pooling justification from assignment_method text
    pool_text = " ".join(a.assignment_method for a in arm_results).lower()
    exclusive_markers = ["mutually exclusive", "disjoint", "one eligible assignment per subject",
                         "distinct eligible keys", "randomized share", "random from"]
    blocking_markers = ["audience expansion", "repeat shoppers", "unlinked roster", "overlap",
                        "cannot be joined", "never used the first-install assignment roster",
                        "refill delivery"]
    justified = any(m in pool_text for m in exclusive_markers)
    blocked = any(m in pool_text for m in blocking_markers)
    pooling_justified = justified and not blocked
    pooling_note = None
    if blocked:
        pooling_note = "assignment_method reports non-exclusive or unlinked roster"
    elif not justified:
        pooling_note = "no mutually-exclusive roster evidence in assignment_method"

    return ComparisonAnalysis(
        comparison_id=comparison_id,
        reported_on=reported_on,
        arms=arm_results,
        multiple_elements_changed=multiple,
        varied_elements=varied,
        isolated_element=(varied[0] if (len(varied) == 1 and not multiple) else None),
        pooling_justified=pooling_justified,
        pooling_note=pooling_note,
        visible=visible,
        source_ids=[comparison_id] + [i for a in arm_results for i in a.outcome_source_ids + a.secondary_source_ids],
    )


def list_comparisons(repo: Repository) -> list[str]:
    rows = repo.query("ab_tests", "SELECT DISTINCT comparison_id FROM ab_tests ORDER BY comparison_id")
    return [r["comparison_id"] for r in rows]
