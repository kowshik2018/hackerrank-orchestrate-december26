# Solution Statement: Marketing Campaign Budget Optimization

## Problem Summary

A marketing agency needs to optimize budget allocation across 30 client campaigns with 500 total requests. For each request, the agent must recommend:
- Which ads to fund
- Where to run them (specific markets/scopes)
- How much budget to allocate

### Business Requirements

1. **Primary Objective**: Varies per client:
   - Minimize cost per qualifying outcome
   - Maximize number of confirmed outcomes
   - Maximize net value (outcomes minus spend)

2. **Secondary Constraint**: Must stay under a threshold (e.g., uninstall rate ≤ 10%)

3. **Budget Constraints**:
   - Client-level budget caps
   - Scope-level spend limits
   - Ad-specific limits

4. **Evidence Requirements**:
   - Only use data published by the decision cutoff date
   - Distinguish between confirmed, pending, and unavailable metrics
   - Handle pending evidence by leaving budget unallocated

## Approach

I used a hybrid AI architecture combining deterministic Python processing with LLM reasoning:

### Phase 1: Deterministic Evidence Retrieval
- Read-only SQLite access to 8 databases
- Evidence packet contains pre-computed metrics for all candidates
- Safe, reproducible, and testable

### Phase 2: Candidate Evaluation
For each (ad, scope) pair:
- Check eligibility flag
- Aggregate qualifying outcomes by delivery
- Calculate cost per outcome
- Evaluate secondary metric against limit
- Apply spend caps

### Phase 3: Budget Allocation
- Greedy algorithm prioritizing by objective
- Secondary metric failure = candidate not funded
- Pending secondary evidence = budget unallocated
- Respect all caps (scope, ad, total budget)

### Phase 4: LLM Reasoning
When LLM credentials are available:
- Reviews evidence packet
- Generates creative recommendations
- Analyzes A/B tests
- Provides rationale and evidence citations

### Phase 5: Output Serialization
- Validates budget invariant
- Formats JSON fields per specification
- Generates CSV with 500 rows

## Technical Implementation

### Key Files

| File | Purpose |
|------|---------|
| `code/main.py` | Entry point, runs full pipeline |
| `code/config.py` | Environment-based configuration |
| `code/data/repository.py` | SQLite data access layer |
| `code/analysis/allocation.py` | Candidate metrics computation |
| `code/analysis/planner.py` | Budget allocation strategy |
| `code/analysis/metrics.py` | Currency-safe arithmetic |
| `code/analysis/evidence_status.py` | Metric status determination |
| `code/agent/orchestrator.py` | LLM reasoning loop |
| `code/agent/tools.py` | Evidence packet builder |
| `code/agent/llm_client.py` | Anthropic API client |
| `code/analysis/output_writer.py` | CSV generation |

### Design Decisions

1. **Integer Cent Storage**: Avoid floating-point errors in currency calculations
2. **Three-Status Metric System**: CONFIRMED, PENDING, UNAVAILABLE
3. **Evidence Packet**: Pre-computes everything before LLM sees it
4. **Budget Invariant**: sum(allocations) + unallocated = budget
5. **Defensive Coding**: Read-only DB, no side effects on data files

## Results

### Validation Status
- ✅ 37/37 sample allocations match expected output
- ✅ 37/37 unallocated budgets correct
- ✅ 37/37 budget invariants hold
- ✅ 270/270 primary/secondary metrics match
- ✅ 0 failures on full 500-case run

### Key Insights Used
- Secondary limits are hard constraints (not just recommendations)
- Scope caps are shared across ads in the same market
- Pending evidence requires unallocated budget
- A/B causal claims only valid when element is isolated

## Lessons Learned

### From Marketing Campaign Analysis
1. Budget optimization is a multi-constraint problem
2. Secondary metrics can be harder to satisfy than primary objectives
3. Data timing matters - cutoff date determines what's fundable
4. A/B tests provide valuable learning for future campaigns

### From System Design
1. Hybrid AI (deterministic + LLM) provides reliability
2. JSON contract design enables verifiable outputs
3. Modular architecture supports testing and debugging
4. Agent tracing is essential for verification

## How to Run

```bash
# Generate output.csv for all 500 requests
python code/main.py

# Sample mode (37 requests with known answers)
python code/main.py --samples

# Without LLM (for development/testing)
python code/main.py --no-llm
```

Set `LLM_API_KEY` environment variable for full scoring run with LLM reasoning.