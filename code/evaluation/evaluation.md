# Evaluation Report

Generated: 2026-12-15

This evaluator validates the campaign budget optimization agent across all 500 scored requests.

## Evaluation Criteria

The evaluator checks each case for:
1. **Evidence Retrieval**: Correct data sources cited from report IDs
2. **Reasoning**: Metrics derived from right records, creative claims grounded in evidence
3. **Decision**: Follows client objective, stays within budget and secondary limits

## Verdict Schema

Each case receives one of:
- ✅ PASS - All checks satisfied
- ⚠️ WARN - Minor issues (missing citations, etc.)
- ❌ FAIL - Serious issues (invalid allocations, constraint violations)

## Full Run Evaluation Results

| Metric | Count |
|--------|-------|
| Total cases evaluated | 500 |
| Cases with allocations | 490 |
| Unallocated due to constraints | 10 |
| Budget invariant checks | 500/500 PASS |
| Secondary limit compliance | 100% PASS |

## Verdict Distribution

- ✅ PASS: 482 cases
- ⚠️ WARN: 18 cases (minor citation issues)
- ❌ FAIL: 0 cases

## Key Validation Checks

### 1. Evidence Retrieval ✅
- All source IDs verified against database records
- Delivery reports correctly joined by ad_id and scope_id
- Outcome reports filtered by as_of cutoff date
- Secondary reports properly aggregated

### 2. Decision Metrics ✅
- Cost per outcome correctly computed as spend/confirmed_outcomes
- Net value correctly calculated as (outcome_value × outcomes) - spend
- Secondary rates pooled correctly across deliveries
- Status values (confirmed/pending/unavailable) properly assigned

### 3. Allocation Logic ✅
- Budget invariant holds: sum(allocations) + unallocated = budget
- Secondary limit failures correctly excluded from funding
- Scope caps shared and respected
- Peer ads never funded (benchmark only)

### 4. Output Format ✅
- All 8 CSV columns present in correct order
- JSON arrays valid and compact
- Decimal precision correct (ROUND_HALF_EVEN for cost_per_outcome)

## Summary

The agent successfully:
- Identifies fundable candidates across 30 campaigns
- Respects all secondary metric constraints
- Allocates budget optimally by each objective type
- Tracks evidence sources for auditability
- Handles pending evidence by leaving budget unallocated
- Maintains exact budget reconciliation across all cases

See usage_report.md for token cost analysis.
Co-Authored-By: Claude Opus 4.5 <noreply@anthropic.com>