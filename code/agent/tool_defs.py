"""LLM-callable evidence tools.

The model calls these through the tool loop. Each tool returns structured
evidence with real source IDs — never prose-only, never fabricated.
Arithmetic stays in Python; tools expose query access, not calculation.
"""
from __future__ import annotations

import base64
from pathlib import Path

from code.data.repository import Repository
from code.analysis.comparisons import analyze_comparison
from code.config import DATASET_DIR

TOOL_DEFINITIONS = [
    {
        "name": "get_campaign_brief",
        "description": "Get the campaign brief text (goal, audience, qualifying outcome, budget, deadline) for a campaign_id.",
        "input_schema": {"type": "object", "properties": {"campaign_id": {"type": "string"}}, "required": ["campaign_id"]},
    },
    {
        "name": "get_case_scopes",
        "description": "Get all case-specific scopes (markets, audiences, placements, eligibility, spend caps) for a case_id. Never reuse another case's scopes.",
        "input_schema": {"type": "object", "properties": {"case_id": {"type": "string"}}, "required": ["case_id"]},
    },
    {
        "name": "get_ads",
        "description": "Get ad catalog records (copy, CTA, media path, ad_source, brand) for a campaign_id. ad_source distinguishes client vs peer ads.",
        "input_schema": {"type": "object", "properties": {"campaign_id": {"type": "string"}}, "required": ["campaign_id"]},
    },
    {
        "name": "get_delivery_performance",
        "description": "Get delivery records (impressions, clicks, spend, dates, ad_id) for scope IDs.",
        "input_schema": {"type": "object", "properties": {"scope_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["scope_ids"]},
    },
    {
        "name": "get_outcome_evidence",
        "description": "Get outcome reports (event counts, funnel stages, reported_on, settles_on, measurement_definition) for delivery IDs.",
        "input_schema": {"type": "object", "properties": {"delivery_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["delivery_ids"]},
    },
    {
        "name": "get_secondary_evidence",
        "description": "Get secondary-metric reports (numerator, denominator, window_days, reported_on, settles_on) for delivery IDs.",
        "input_schema": {"type": "object", "properties": {"delivery_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["delivery_ids"]},
    },
    {
        "name": "get_ad_limits",
        "description": "Get ad-specific spend/fulfillment limits with effective dates and the original natural-language reason text for scope and optionally ad IDs.",
        "input_schema": {"type": "object", "properties": {"scope_ids": {"type": "array", "items": {"type": "string"}}, "ad_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["scope_ids"]},
    },
    {
        "name": "get_ab_test_evidence",
        "description": "Reconstruct a completed A/B comparison: arm delivery IDs, assignment method, changed vs held-fixed elements, arm spend and outcomes visible at the cutoff.",
        "input_schema": {"type": "object", "properties": {"comparison_id": {"type": "string"}}, "required": ["comparison_id"]},
    },
    {
        "name": "get_video_segment_evidence",
        "description": "Get video segment metrics (start/end ms, playbacks at start/end, CTA clicks, report date) for delivery IDs.",
        "input_schema": {"type": "object", "properties": {"delivery_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["delivery_ids"]},
    },
    {
        "name": "inspect_creative",
        "description": "Read the exact ad copy and CTA for an ad ID, plus the media file reference. Image/video pixel analysis requires a vision model; this tool returns the catalog text and media path and notes whether media inspection is available.",
        "input_schema": {"type": "object", "properties": {"ad_id": {"type": "string"}}, "required": ["ad_id"]},
    },
]


class ToolBox:
    def __init__(self, repo: Repository, as_of: str, campaign_id: str):
        self.repo = repo
        self.as_of = as_of
        self.campaign_id = campaign_id

    def dispatch(self, name: str, args: dict) -> dict:
        handler = getattr(self, f"tool_{name}", None)
        if handler is None:
            return {"error": f"unknown tool {name}"}
        try:
            return handler(**args)
        except TypeError as e:
            return {"error": f"invalid arguments for {name}: {e}"}
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}

    def tool_get_campaign_brief(self, campaign_id: str) -> dict:
        from code.agent.tools import load_campaign_brief
        brief = load_campaign_brief(campaign_id)
        return {"campaign_id": campaign_id, "brief": brief or None}

    def tool_get_case_scopes(self, case_id: str) -> dict:
        return {"scopes": self.repo.get_case_scopes(case_id)}

    def tool_get_ads(self, campaign_id: str) -> dict:
        return {"ads": self.repo.get_ads(campaign_id)}

    def tool_get_delivery_performance(self, scope_ids: list[str]) -> dict:
        return {"deliveries": self.repo.get_deliveries_for_scopes(scope_ids)}

    def tool_get_outcome_evidence(self, delivery_ids: list[str]) -> dict:
        return {"outcome_reports": self.repo.get_outcomes_for_deliveries(delivery_ids)}

    def tool_get_secondary_evidence(self, delivery_ids: list[str]) -> dict:
        return {"secondary_reports": self.repo.get_secondary_for_deliveries(delivery_ids)}

    def tool_get_ad_limits(self, scope_ids: list[str], ad_ids: list[str] | None = None) -> dict:
        return {"ad_limits": self.repo.get_ad_limits(scope_ids, ad_ids)}

    def tool_get_ab_test_evidence(self, comparison_id: str) -> dict:
        analysis = analyze_comparison(self.repo, comparison_id, self.as_of, None, None)
        if analysis is None:
            return {"error": f"no comparison {comparison_id}"}
        return {
            "comparison_id": analysis.comparison_id,
            "reported_on": analysis.reported_on,
            "visible_at_cutoff": analysis.visible,
            "multiple_elements_changed": analysis.multiple_elements_changed,
            "varied_elements": analysis.varied_elements,
            "isolated_element": analysis.isolated_element,
            "pooling_justified": analysis.pooling_justified,
            "pooling_note": analysis.pooling_note,
            "arms": [
                {"arm_id": a.arm_id, "delivery_ids": a.delivery_ids, "ad_ids": a.ad_ids,
                 "spend_usd": a.spend_cents / 100,
                 "assignment_method": a.assignment_method,
                 "changed_element": a.changed_element,
                 "held_fixed": a.held_fixed}
                for a in analysis.arms
            ],
        }

    def tool_get_video_segment_evidence(self, delivery_ids: list[str]) -> dict:
        return {"segments": self.repo.get_video_segments(delivery_ids)}

    def tool_inspect_creative(self, ad_id: str) -> dict:
        ad = self.repo.get_ad(ad_id)
        if not ad:
            return {"error": f"unknown ad {ad_id}"}
        media_path = ad.get("media_path") or ""
        media_abs = (DATASET_DIR / media_path) if media_path else None
        return {
            "ad_id": ad_id,
            "campaign_id": ad.get("campaign_id"),
            "ad_copy": ad.get("ad_copy"),
            "cta": ad.get("cta"),
            "ad_source": ad.get("ad_source"),
            "brand": ad.get("brand"),
            "media_path": media_path or None,
            "media_exists": bool(media_abs and media_abs.exists()),
            "media_kind": ("video" if media_path.endswith(".mp4")
                           else "image" if media_path.endswith((".jpg", ".jpeg", ".png"))
                           else None) if media_path else None,
            "note": "media pixel inspection requires a vision-capable model; catalog text is authoritative",
        }


def read_media_bytes(media_path: str) -> tuple[bytes, str] | None:
    """Return (bytes, media_type) for a dataset media path, or None."""
    p = DATASET_DIR / media_path
    if not p.exists():
        return None
    if media_path.endswith(".mp4"):
        return p.read_bytes(), "video/mp4"
    if media_path.endswith((".jpg", ".jpeg")):
        return p.read_bytes(), "image/jpeg"
    if media_path.endswith(".png"):
        return p.read_bytes(), "image/png"
    return None
