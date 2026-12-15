"""Reasoning agent — bounded tool-using LLM loop over the evidence packet.

Phase flow: the packet gives deterministic evidence; the LLM interprets the
question, may call evidence tools, and produces a structured decision
(allocation review, creative recommendations, comparisons, rationale).
Deterministic arithmetic, ranking and validation stay in Python; the model
may not override numeric validation or fabricate source IDs.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from code.agent.llm_client import LLMClient, LLMUnavailable
from code.agent.tool_defs import TOOL_DEFINITIONS, ToolBox
from code.data.repository import Repository
from code.agent.tools import build_evidence_packet

SYSTEM_PROMPT = """You are a marketing allocation agent for a media agency.
You receive a client's request plus a pre-computed evidence packet (deterministic
retrieval and metric calculations from the campaign databases). Your job:

1. Interpret the client's question: what exactly are they asking for? Note any
   constraints in the natural-language question that the structured fields don't
   capture (named ads to prefer, placements that are blocked, approval or
   language conditions, pending results, required tests, rounding rules).
2. Review the candidates. Respect these hard rules:
   - A candidate whose secondary metric FAILS the limit is never funded.
   - A candidate whose secondary evidence is pending/unavailable cannot be
     claimed to pass; it is not funded today (the planner leaves that budget
     unallocated and you should explain why).
   - Peer ads are benchmarks only; they are never funded.
   - Spending respects scope caps and ad-specific caps already applied.
3. Decide creative recommendations only when grounded in actual ad copy, CTA,
   or completed A/B evidence. Cite the exact copy line or element. Never invent
   visual details for media you have not inspected.
4. For comparisons: give an element-specific causal claim ONLY when the test
   isolated that element. When multiple elements changed, describe it as a
   full-ad variant comparison.
5. Write a concise rationale explaining: why the funded placements fit the
   client's objective and secondary limit, why other candidates were rejected,
   and why any budget remains unallocated.

You may call tools to retrieve more evidence (case scopes, ads, deliveries,
outcomes, secondary reports, ad limits, A/B tests, video segments, creative).

Respond with a final JSON object (no markdown fence) shaped exactly:
{
  "creative_recommendations": [{"ad_variant_id": "ad_12" or null,
      "element": "...", "proposed_change": "...", "reference": "..." or null}],
  "comparisons": [ ... see instructions ... ],
  "evidence_refs": [{"source_id": "...", "detail": "..."}],
  "rationale": "..."
}

Rules for "comparisons":
- analyzed: {"status":"analyzed","comparison_id":"ab-test_01","arms":["arm_01","arm_02"],
  "varied":["..."],"held_fixed":["..."],"finding":"..."}
- proposed: {"status":"proposed","comparison_id":null,"arms":["a","b"],
  "varied":["..."],"held_fixed":["..."],"decision_rule":"..."}
- Only include comparisons the request calls for.

evidence_refs must use ONLY source IDs present in the packet or tool results
(report IDs like outcome-report_07, secondary-report_03, ab-test_01,
ad-limit_01, delivery_12, case IDs). Never fabricate an ID.
Keep the rationale under 120 words, evidence-based, no filler.
"""


@dataclass
class AgentResult:
    decision: dict
    tool_trace: list[dict] = field(default_factory=list)
    model_text: str | None = None
    rounds_used: int = 0
    errors: list[str] = field(default_factory=list)


def run_agent(llm: LLMClient, repo: Repository, case: dict, packet: dict) -> AgentResult:
    toolbox = ToolBox(repo, case["as_of"], case["campaign_id"])
    messages = [
        {"role": "user", "content": json.dumps({
            "request": {k: case[k] for k in (
                "case_id", "campaign_id", "question", "as_of", "decision_deadline",
                "budget_usd", "objective", "success_event", "outcome_value_usd",
                "incentive_cost_usd", "secondary_metric", "secondary_operator",
                "secondary_limit_pct") if k in case},
            "evidence_packet": packet,
        }, ensure_ascii=False)},
    ]
    tool_trace: list[dict] = []
    errors: list[str] = []
    final_text: str | None = None
    rounds = 0

    for rounds in range(1, llm.config.max_tool_rounds + 1):
        resp = llm.decide(SYSTEM_PROMPT, messages, TOOL_DEFINITIONS)
        if resp.text:
            final_text = resp.text
        if not resp.tool_calls:
            break
        messages.append({"role": "assistant", "content": resp.raw.content})
        results = []
        for tc in resp.tool_calls:
            out = toolbox.dispatch(tc["name"], tc["input"] or {})
            tool_trace.append({"tool": tc["name"], "args": tc["input"], "summary": str(out)[:200]})
            results.append({
                "type": "tool_result",
                "tool_use_id": tc["id"],
                "content": json.dumps(out, ensure_ascii=False),
            })
        messages.append({"role": "user", "content": results})

    decision = _parse_decision(final_text, errors)
    return AgentResult(decision=decision, tool_trace=tool_trace,
                       model_text=final_text, rounds_used=rounds, errors=errors)


def _parse_decision(text: str | None, errors: list[str]) -> dict:
    if not text:
        errors.append("no model text to parse")
        return {}
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.startswith("json"):
            cleaned = cleaned[4:]
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError as e:
        errors.append(f"decision JSON parse failed: {e}")
        return {}
