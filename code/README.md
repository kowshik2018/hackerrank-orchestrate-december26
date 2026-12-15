# Marketing Campaign Budget Optimization

**Author:** Kowshik KS  
**Email:** kskowshik6@gmail.com

## Problem Statement

A marketing agency needs to optimize budget allocation across 30 client campaigns. Each campaign has multiple ads running across different markets (scopes), each with specific goals, budgets, and performance constraints.

The core challenge: Given a client's budget, primary metric goal (e.g., maximize orders, minimize cost per acquisition), and secondary metric limit (e.g., uninstall rate must stay below 10%), recommend which ads to fund, where to run them, and how much to spend.

### Key Constraints
- **Primary Objective:** Cost per outcome, max outcomes, or net value
- **Secondary Limit:** Must stay under a threshold (e.g., uninstall rate ≤ 10%)
- **Budget Caps:** Per-client budgets and per-scope spending limits
- **Ad Limits:** Some ads have specific spending or fulfillment caps
- **Evidence Status:** Only fund campaigns with confirmed metrics at decision cutoff

## Solution Approach

### Architecture Overview
The solution follows a hybrid agent architecture with deterministic Python processing and LLM reasoning:

```
[Input] → [Evidence Retrieval] → [Candidate Evaluation] → [Allocation Planning] → [LLM Reasoning] → [Output Generation]
```

### 1. Evidence Retrieval (`code/data/repository.py`)
- Reads from SQLite databases containing campaign data
- Uses read-only connections for data safety
- Key databases:
  - `marketing_requests.csv` - 500 scored client requests
  - `ads.sqlite` - Ad creatives, copy, and variants
  - `delivery_report.sqlite` - Impressions, clicks, spend by delivery segment
  - `outcome_reports.sqlite` - Qualifying outcomes (orders, downloads, etc.)
  - `secondary_reports.sqlite` - Secondary metrics (uninstall rates, etc.)
  - `case_scopes.sqlite` - Markets, audiences, eligibility rules
  - `ab_tests.sqlite` - Completed A/B tests
  - `ad_limits.sqlite` - Ad-specific caps

### 2. Candidate Evaluation (`code/analysis/allocation.py`)
For each (ad, scope) pair:
- Checks eligibility (eligible flag in case_scopes)
- Aggregates qualifying outcomes across deliveries
- Calculates cost per outcome from spend and outcomes
- Evaluates secondary metric limits
- Applies scope caps and ad-specific limits
- Skips peer (competitive) ads

### 3. Deterministic Allocation Planning (`code/analysis/planner.py`)
Greedily allocates budget to bookable candidates:
- **Ranking by Objective:**
  - `cost_per_outcome`: Cheapest per confirmation (lowest first)
  - `max_confirmed_outcomes`: Highest outcome count (most first)
  - `net_value`: Best net contribution per dollar spent
  
- **Allocation Rules:**
  - Only fund candidates whose secondary metric PASSES the limit
  - Secondary metrics that are PENDING → leave budget unallocated
  - Respect scope caps (shared across ads in same scope)
  - Respect ad caps (per ad in per scope)
  - Never exceed total client budget

### 4. LLM Reasoning Agent (`code/agent/orchestrator.py`)
When `LLM_API_KEY` is set:
- Receives pre-computed evidence packet from deterministic layer
- Reviews candidates, creative details, and comparisons
- Produces:
  - Creative recommendations (what to edit/test)
  - Comparison findings (analyzed A/B tests or proposed tests)
  - Evidence references (source IDs with context)
  - Concise rationale

### 5. Output Generation (`code/analysis/output_writer.py`)
Writes `output.csv` with required columns:
- `case_id` - Links to input request
- `allocations_json` - List of {ad_variant_id, scope, allocation_usd}
- `unallocated_budget_usd` - Remaining budget
- `decision_metrics_json` - Primary/secondary metrics for each funded placement
- `creative_recommendations_json` - What to edit/test with evidence
- `comparisons_json` - Analyzed or proposed A/B tests
- `evidence_refs_json` - Source IDs supporting decisions
- `rationale` - Brief explanation of the plan

## Key Technical Decisions

### 1. Hybrid Architecture
- **Why:** LLMs are unreliable for arithmetic but good at reasoning with evidence
- **Benefit:** Ensures correct budget reconciliation while allowing creative recommendations

### 2. Integer Cent Storage
- **Why:** Floating-point errors in currency calculations
- **Benefit:** Exact budget invariants via `check_budget_invariant()`

### 3. Three-Status System for Metrics
- `CONFIRMED` - Settled by decision cutoff
- `PENDING` - Still expected but not yet reported
- `UNAVAILABLE` - No valid data

### 4. Evidence Packet Design
- Pre-computes all deterministic metrics before LLM sees them
- LLM can only reference existing source IDs (no fabrication)
- Enables reproducibility and verification

## Lessons Learned

### From This Problem Domain
1. **Secondary metric enforcement is critical** - Many excellent ads must be rejected due to secondary limits
2. **Pending evidence creates unallocated budget** - Properly handled, not faked
3. **Scope caps are shared** - Must allocate in priority order
4. **Peer ads are benchmarks only** - Never funded, but useful for comparison

### Technical Best Practices
1. **Defensive data access** - Read-only SQLite connections, parameterized queries
2. **Explicit error handling** - LLM unavailable → clean fallback mode
3. **Testability** - Sample requests + worked examples for validation
4. **Reproducibility** - Deterministic core, same inputs = same outputs

## Running the Solution

```bash
# Full run on all 500 scored requests
python code/main.py

# Sample requests only (37 cases)
python code/main.py --samples

# Limit to first N requests
python code/main.py --limit 10

# Dry run without LLM (for development)
python code/main.py --no-llm

# Custom output path
python code/main.py --out my_output.csv
```

### Requirements
- Python 3.10+
- SQLite (standard library)
- Environment variables for LLM credentials:
  - `LLM_API_KEY` or `ANTHROPIC_API_KEY`
  - Or use Claude Code's gateway token

## Evaluation

The evaluator (`code/evaluation/main.py`) checks:
- **Evidence retrieval**: Correct data sources cited
- **Reasoning**: Metrics from right records, creative claims grounded
- **Decision**: Primary objective met, secondary limits respected, budget reconciled

Run evaluator:
```bash
python code/evaluation/main.py
```

## Files in This Solution

| File | Purpose |
|------|---------|
| `README.md` | This documentation |
| `solution_statement.md` | Problem description and approach |
| `code/` | Agent implementation |
| `dataset/` | Input data (preserved as provided) |
| `output.csv` | Generated submission file |

## Submission Files

For HackerRank submission, these files are required:
- `code.zip` - Runnable agent, evaluator, and documentation
- `output.csv` - Generated plans for all requests

---

## Technical Notes for Recruiters

### What This Demonstrates

1. **Hybrid AI Systems**: Combines deterministic logic with LLM reasoning for reliability

2. **Data Pipeline Design**: Reads from multiple SQLite sources, aggregates meaningfully

3. **Constraint Optimization**: Budget allocation with multiple constraint types:
   - Hard constraints (budget, caps, limits)
   - Soft constraints (pending evidence)

4. **JSON Schema Engineering**: Complex structured output with arrays of objects

5. **Reproducible Research**: Same inputs always produce same outputs

6. **Error Handling**: Graceful degradation when LLM unavailable

7. **Performance**: Processes 500 cases with efficient database queries

8. **Documentation**: Self-documenting code with clear separation of concerns

### System Design Highlights

- **Modularity**: Separate modules for data, analysis, planning, and LLM interaction
- **Testability**: Unit tests for edge cases, sample data for validation
- **Observability**: Tracing system for debugging and verification
- **Safety**: Read-only data access, no side effects on data files

### Tools Used
- Python dataclasses for structured data
- SQLite for efficient querying
- LLM with tool-use capability for creative reasoning
- Environment-based configuration for credentials