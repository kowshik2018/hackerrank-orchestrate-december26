# Marketing Campaign Budget Optimization System

**Author:** Kowshik KS  
**Email:** kskowshik6@gmail.com

---

## Executive Summary

This repository contains a hybrid campaign-budget optimization agent built for the HackerRank Orchestrate challenge. It processes 500 marketing requests across 30 campaigns, recommends eligible ad placements and budget splits, and produces the CSV contract required by the challenge.

The allocation decision is deterministic and auditable. An optional Anthropic/Claude reasoning layer adds creative recommendations, A/B-test analysis, evidence references, and a concise rationale; it does not perform or override financial calculations.

---

## 1. Problem Statement (In Simple Words)

Imagine you are managing marketing budgets for 30 different companies. Each company gives you a fixed budget and two rules:

1. **The Primary Goal**: Maximize results (e.g., get the lowest cost per order, the highest total verified sales, or the best net value after ad spend).
2. **The Secondary Limit**: Protect a key metric (e.g., keep app uninstalls below 10%, or keep delivery failures under 6%). If an ad is cheap but breaks this limit, **you cannot fund it**.

Furthermore, you are working under a strict **evidence cutoff date** (you can only use historical data published up to that exact day/time), market eligibility rules, and ad-specific spending caps.

**The Challenge:** Build an intelligent agent that analyzes millions of data points across SQLite databases, evaluates every ad in every eligible region, enforces hard constraints, and outputs a mathematically sound budget allocation plan.

---

## 2. Solution Architecture

I used a hybrid architecture so that the hard financial and compliance rules remain reproducible:

1. **Read-only evidence retrieval.** The repository layer reads campaign requests, scopes, ads, delivery reports, outcome reports, secondary reports, limits, A/B tests, and video-segment data from the supplied CSV and SQLite files.
2. **Deterministic candidate evaluation.** For each eligible `(ad, scope)` pair, Python aggregates the requested qualifying outcome, computes the primary metric, pools the secondary rate, and applies published spend limits.
3. **Deterministic allocation.** Candidates that are peer ads, fail the secondary limit, or cannot prove the limit at the `as_of` cutoff are not funded. The planner then ranks the remaining candidates by the request objective and allocates within budget and caps.
4. **Optional qualitative reasoning.** When valid LLM credentials are available, the agent receives a structured evidence packet and can inspect supported creative and comparison data before generating grounded qualitative fields.
5. **Validation and serialization.** The output writer enforces the required CSV schema and validates JSON fields. The evaluator replays deterministic evidence and allocation checks against saved traces.

_Note: This solution was developed and refined with the assistance of **Claude Code**, Anthropic's official coding assistant._

---

## 3. Implementation Details

The codebase in `code/` is structured with clean separation of concerns:

- **`code/data/repository.py`**: Read-only, parameterized access to the eight SQLite databases.
- **`code/analysis/evidence_status.py`**: Enforces the `as_of` cutoff and models evidence as `confirmed`, `pending`, or `unavailable`. A missing report is never silently converted to zero.
- **`code/analysis/metrics.py`**: Stores currency as integer cents internally; cost-per-outcome is rounded with `ROUND_HALF_EVEN`.
- **`code/analysis/allocation.py`**: Evaluates each eligible client-ad and market-scope pair. It aggregates qualifying outcomes and pools secondary rates using their underlying numerators and denominators.
- **`code/analysis/planner.py`**: Applies the objective-specific ranking and consumes total budget, shared scope caps, and ad-specific caps. It checks the budget invariant for every plan.
- **`code/analysis/reservations.py`**: Handles the special mutually exclusive full-budget reservation cases, including historical-rate projections and signed contribution terms.
- **`code/analysis/comparisons.py`**: Reconstructs completed A/B tests and prevents element-level causal claims when multiple creative elements changed.
- **`code/agent/`**: Builds compact evidence packets and runs a bounded optional Anthropic tool loop for qualitative fields only.
- **`code/evaluation/main.py`**: Replays evidence, allocation, metric, comparison, creative-reference, and schema checks from agent traces.

---

## 4. Decision Rules Implemented

1. **Use only cutoff-visible evidence.** Reports published after `as_of` are ignored; reports that settle after the cutoff remain pending.
2. **Treat the secondary metric as a hard gate.** A candidate is funded only when it has confirmed evidence that it meets the client’s limit.
3. **Fund client ads, not peer ads.** Peer ads are retained as benchmarks but never become allocations.
4. **Rank only confirmed primary metrics.** The planner selects the lowest confirmed cost per outcome, highest confirmed outcome count, or highest confirmed net value per spend dollar, depending on the case.
5. **Respect every cap.** Scope caps are shared by all ads in a scope; ad limits are applied in addition to the total campaign budget.
6. **Leave unsupported spend unallocated.** Pending evidence and exhausted caps result in explicit unallocated budget rather than an unsupported recommendation.

## 5. Running the Solution

### Prerequisites

- Python 3.10+
- SQLite3

### Commands

```bash
# Run the full pipeline (500 requests; uses the LLM if credentials are available)
python code/main.py

# Run on sample marketing requests (37 cases)
python code/main.py --samples

# Run deterministic allocation only (useful for local testing; not a final qualitative submission)
python code/main.py --no-llm

# Run the evaluator
python code/evaluation/main.py
```

Set one of `LLM_API_KEY`, `ANTHROPIC_API_KEY`, or `ANTHROPIC_AUTH_TOKEN` to enable the qualitative agent. Without credentials, the program still creates mathematically valid deterministic allocations but marks the rationale as an agent-unavailable fallback and does not generate creative or comparison content.

## 6. Current Verification Status

- The deterministic test suite contains 55 tests: 54 pass and 1 integration check is skipped until `sample_run.csv` is generated.
- The deterministic planner matches all 37 supplied sample allocation and unallocated-budget results.
- The current `output.csv` and `agent_traces/traces_output.jsonl` each contain 500 cases.

Before final submission, rerun the full pipeline with LLM credentials and then regenerate the evaluator report from that exact trace file. This ensures the qualitative output fields and the recorded evaluation correspond to the submitted CSV.
