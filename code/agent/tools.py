"""Evidence packet builder — compact structured evidence per case.

Deterministic retrieval feeds this packet to the LLM. The LLM may request
more evidence via tools; the packet is the initial context.
"""
from __future__ import annotations

import re

from code.data.repository import Repository
from code.analysis.allocation import evaluate_candidates, Candidate
from code.analysis.comparisons import analyze_comparison, list_comparisons
from code.analysis.metrics import cents_to_usd, to_number
from code.config import DATASET_DIR


def load_campaign_brief(campaign_id: str) -> str | None:
    """Locate the campaign brief markdown for a campaign."""
    briefs = DATASET_DIR / "campaign_briefs"
    if not briefs.exists():
        return None
    for f in briefs.glob("*.md"):
        text = f.read_text(encoding="utf-8", errors="replace")
        if campaign_id in text:
            return text
    return None


# Signed-contribution terms stated inside the natural-language question,
# e.g. "$22 per qualifying unit for ad_09 and $25 for ad_11".
# Second pattern: "and $25 for ad_11" (list continuation after a first term).
_SIGNED_TERM_RE = re.compile(
    r"\$(\d+(?:\.\d+)?)\s+per\s+(?:qualifying\s+)?(?:unit|order|outcome|claim|download|"
    r"install|drive|purchase|basket|project|workflow|appointment|household)\s+(?:terms?\s+)?"
    r"(?:for|of)\s+(ad_\d+)", re.IGNORECASE)
_SIGNED_TERM_CONT_RE = re.compile(
    r"(?:and|,)\s*\$(\d+(?:\.\d+)?)\s+for\s+(ad_\d+)\b", re.IGNORECASE)


def extract_signed_contribution_terms(question: str) -> dict[str, float]:
    """Per-ad unit contribution values stated in the question.

    Returns {ad_id: usd_per_outcome}. Only explicit "$N per <unit> for
    ad_X" phrases (and "and $N for ad_X" continuations of such a list) are
    captured; nothing is inferred.
    """
    terms: dict[str, float] = {}
    for m in _SIGNED_TERM_RE.finditer(question):
        terms[m.group(2)] = float(m.group(1))
    if terms:
        for m in _SIGNED_TERM_CONT_RE.finditer(question):
            terms.setdefault(m.group(2), float(m.group(1)))
    return terms


def build_evidence_packet(repo: Repository, case: dict) -> dict:
    case_id = case["case_id"]
    as_of = case["as_of"]
    campaign_id = case["campaign_id"]
    scopes = repo.get_case_scopes(case_id)

    # Financial terms stated in the question override empty structured
    # columns (e.g. "signed contribution ... $22 per qualifying unit for
    # ad_09 ... already reflect returns and offer credits").
    question = case.get("question") or ""
    signed_terms = extract_signed_contribution_terms(question)
    eff_case = dict(case)
    if signed_terms and not to_number(case.get("outcome_value_usd")):
        eff_case["outcome_value_usd"] = "SIGNED_TERMS_PER_AD"
        eff_case["_signed_terms"] = signed_terms

    candidates, deliveries = evaluate_candidates(repo, eff_case, scopes, as_of, campaign_id)

    # comparisons relevant to this campaign's deliveries
    delivery_ids = {d["delivery_id"] for d in deliveries}
    relevant_comparisons = []
    for comp_id in list_comparisons(repo):
        rows = repo.query("ab_tests", "SELECT delivery_id FROM ab_tests WHERE comparison_id = ?", (comp_id,))
        arm_deliveries = {r["delivery_id"] for r in rows}
        if arm_deliveries & delivery_ids:
            relevant_comparisons.append(comp_id)

    packet = {
        "case": {
            "case_id": case_id,
            "campaign_id": campaign_id,
            "objective": case.get("objective"),
            "success_event": case.get("success_event"),
            "budget_usd": case.get("budget_usd"),
            "as_of": as_of,
            "decision_deadline": case.get("decision_deadline"),
            "secondary_metric": case.get("secondary_metric"),
            "secondary_operator": case.get("secondary_operator"),
            "secondary_limit_pct": case.get("secondary_limit_pct"),
            "outcome_value_usd": case.get("outcome_value_usd"),
            "incentive_cost_usd": case.get("incentive_cost_usd"),
            "question": case.get("question"),
        },
        "campaign_brief": load_campaign_brief(campaign_id),
        "scopes": [
            {k: s[k] for k in ("scope_id", "region", "audience", "platform", "channel",
                               "device", "os", "language", "age_band", "eligible",
                               "max_spend_usd")}
            for s in scopes
        ],
        "candidates": [_candidate_view(c) for c in candidates],
        "deliveries": [
            {"delivery_id": d["delivery_id"], "scope_id": d["scope_id"],
             "ad_id": d["ad_id"], "delivery_date": d["delivery_date"],
             "spend_usd": d["spend_usd"], "impressions": d["impressions"],
             "clicks": d["clicks"]}
            for d in deliveries
        ],
        "relevant_comparisons": relevant_comparisons,
    }
    return packet


def _candidate_view(c: Candidate) -> dict:
    m = c.metrics
    q = m.qualifying_outcomes
    s = m.secondary
    return {
        "ad_id": m.ad_id,
        "scope_id": m.scope_id,
        "is_peer": c.is_peer,
        "bookable": c.bookable,
        "spend_usd": cents_to_usd(m.observed_spend_cents),
        "qualifying_outcomes": {
            "value": q.value, "status": q.status, "sources": q.source_ids,
        } if q else None,
        "cost_per_outcome": m.cost_per_outcome,
        "cost_per_outcome_status": m.cost_per_outcome_status,
        "net_value": m.net_value,
        "net_value_per_dollar": m.net_value_per_dollar,
        "net_value_status": m.net_value_status,
        "secondary": {
            "value": s.value, "status": s.status,
            "numerator": s.numerator, "denominator": s.denominator,
            "sources": s.source_ids,
        } if s else None,
        "meets_limit": m.meets_limit,
        "scope_cap_usd": cents_to_usd(c.scope_cap_cents) if c.scope_cap_cents is not None else None,
        "ad_cap_usd": cents_to_usd(c.ad_cap_cents) if c.ad_cap_cents is not None else None,
        "ad_limit_reasons": c.ad_limit_reasons,
        "delivery_ids": c.delivery_ids,
    }
