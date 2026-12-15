# Marketing Campaign Budget Optimization System

**Author:** Kowshik KS  
**Email:** kskowshik6@gmail.com

---

## Executive Summary

This repository contains an enterprise-grade AI-powered budget allocation and campaign optimization agent built for the HackerRank Orchestrate challenge. The system automates complex marketing decisions across 30 client campaigns, determining optimal ad placements, budget splits, and creative recommendations while respecting strict multi-metric performance constraints.

---

## 1. Problem Statement (In Simple Words)

Imagine you are managing marketing budgets for 30 different companies. Each company gives you a fixed budget and two rules:

1. **The Primary Goal**: Maximize results (e.g., get the lowest cost per order, the highest total verified sales, or the best net value after ad spend).
2. **The Secondary Limit**: Protect a key metric (e.g., keep app uninstalls below 10%, or keep delivery failures under 6%). If an ad is cheap but breaks this limit, **you cannot fund it**.

Furthermore, you are working under a strict **evidence cutoff date** (you can only use historical data published up to that exact day/time), market eligibility rules, and ad-specific spending caps.

**The Challenge:** Build an intelligent agent that analyzes millions of data points across SQLite databases, evaluates every ad in every eligible region, enforces hard constraints, and outputs a mathematically sound budget allocation plan.

---

## 2. How I Approached the Problem

Instead of relying purely on an LLM (which is prone to arithmetic errors and hallucinations when crunching financial data), I designed a **Hybrid AI Architecture**:

1. **Deterministic Core (Python)**: All financial calculations, currency conversions (integer cents), metric aggregations, cutoff enforcement, and budget invariant checks are handled entirely in robust Python code. This guarantees 100% mathematical precision and reproducibility.
2. **LLM Reasoning Layer (Claude)**: Once the deterministic engine evaluates and ranks candidate ad placements, an LLM reasoning agent reviews the structured "evidence packet" to generate qualitative insights, creative recommendations, and A/B test analysis.
3. **Automated Evaluation**: Built an independent evaluator (`code/evaluation/main.py`) that audits every decision from data retrieval to final allocation.

_Note: This solution was developed and refined with the assistance of **Claude Code**, Anthropic's official coding assistant._

---

## 3. How the Solution Is Implemented (Codebase Breakdown)

The codebase in `code/` is structured with clean separation of concerns:

- **`code/data/repository.py`**: A read-only SQLite data access layer that safely queries 8 relational databases (`marketing_requests.csv`, `ads.sqlite`, `delivery_report.sqlite`, `outcome_reports.sqlite`, `secondary_reports.sqlite`, `case_scopes.sqlite`, `ab_tests.sqlite`, `ad_limits.sqlite`).
- **`code/analysis/metrics.py`**: A currency-safe arithmetic engine using Python's `Decimal` with `ROUND_HALF_EVEN` quantization to prevent floating-point drift.
- **`code/analysis/evidence_status.py`**: Implements strict temporal cutoff policies (`as_of`), classifying reports into `CONFIRMED`, `PENDING`, or `UNAVAILABLE`. Pending evidence correctly halts funding and leaves budget unallocated.
- **`code/analysis/allocation.py` & `planner.py`**: Candidate evaluation and greedy allocation engine. Enforces shared scope caps, ad-specific spending limits, and disqualifies any ad failing secondary metric thresholds.
- **`code/agent/orchestrator.py` & `tools.py`**: Bounded tool-using LLM reasoning loop that formats evidence packets and produces structured JSON decision outputs.
- **`code/evaluation/main.py`**: Comprehensive evaluation suite auditing evidence citations, metric logic, and decision compliance.

---

## 4. Key Lessons Learned

1. **Arithmetic Must Be Deterministic**: LLMs cannot reliably divide spend by counts across thousands of rows. Handing math to Python and reasoning to the LLM creates an invincible combination.
2. **Constraints Are Absolute**: In marketing optimization, secondary limits (like maximum error rates) are non-negotiable. An ad with a 5% cheaper cost per order is worthless if its uninstall rate breaches the client limit.
3. **Handle Pending Evidence Gracefully**: When reporting data is delayed past the cutoff date, assuming failure or success leads to bad decisions. Leaving budget unallocated with a clear explanation is the correct business behavior.
4. **Data Timing Is Everything**: Enforcing historical cutoff dates (`as_of`) prevents look-ahead bias and accurately simulates real-world decision-making under uncertainty.

## 5. Running the Solution

### Prerequisites

- Python 3.10+
- SQLite3

### Commands

```bash
# Run the full pipeline (processes all requests and writes output.csv)
python code/main.py

# Run on sample marketing requests (37 cases)
python code/main.py --samples

# Run deterministic pipeline without LLM (for testing/offline development)
python code/main.py --no-llm

# Run the evaluator
python code/evaluation/main.py
```
