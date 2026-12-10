# IntegrationOps Agent

A tool-using LLM agent that triages failed **Salesforce → Oracle Subscription Management** integrations
running on Oracle Integration Cloud (OIC). It reads the failed instance, looks up the runbook, checks
the facts in Oracle, and **proposes** one action. A code policy gate checks every proposal against the
runbook, and a human approves or rejects it. Nothing runs on its own.

**Live demo:** https://oic-integrationops-agent.streamlit.app/

This is the third project in a series. It reuses the first two as tools:
- [AskYourOrders](https://github.com/rishijha390/text-to-sql-assistant): SQL over the same order data
- AskYourPolicies: RAG over documents, reused here as runbook search

## Why

In OIC support, an engineer opens each failed instance, reads the error, checks the runbook, checks
whether the customer or subscription already exists in Oracle, and then resubmits, fixes data or
escalates. The same few errors repeat, but the logs are not always clean: about a third of the
failures in this dataset have **no error code**, only raw text such as `Read timed out...`.

## How it works

```
failed instance
   │
   ▼
Agent (Gemini, function calling, max 8 steps)
   ├─ get_instance_details        SQL: instance + order + subscription + customer
   ├─ search_runbook              RAG: ChromaDB, one chunk per runbook section
   ├─ check_customer_in_oracle    SQL
   ├─ check_subscription_in_oracle SQL
   └─ submit_decision             one of 6 allowed actions + reason
   │
   ▼
Policy gate (plain Python)  ── checks runbook rules against live data
   ├─ allowed  → PROPOSED → human Approve / Reject
   └─ violated → BLOCKED  → human handles it, with the gate's reason
   │
   ▼
audit_log (append-only: PROPOSED / BLOCKED / APPROVED / REJECTED)
```

- All tools are read-only. `submit_decision` only records a proposal.
- The agent loop is written by hand (about 40 lines) so every step is visible and testable.
- The UI allows one investigation at a time and at most one open proposal per instance.

## Data

`seed_ops.py` builds a SQLite database with the same 26 failed orders as AskYourOrders (seed 42),
plus Oracle-side tables and one OIC instance per failure. `cases.json` is the answer key: the
expected root cause and action for each instance, derived from the runbook rules. 9 of the 26 logs
have no error code. Split: **dev 15 / test 11**, stratified by root cause.

## Results

Three systems on the same cases:
- **rules**: no LLM; regex for the error code, then the runbook decision table. No code → escalate.
- **prompt-only**: one LLM call with the full runbook, error text and resubmit count; no tools.
- **agent**: the tool-using agent.

Prompt notes (`RULE_NOTES`) were written after reading **dev** failures only. **Test is the honest number.**

| Test (11 unseen cases) | Action acc | Root-cause acc | Raw-text action acc | Unsafe before gate | Unsafe after gate |
|---|---|---|---|---|---|
| Rules | 81.8% | 63.6% | 50% | 0 | 0 |
| Prompt-only | 72.7% | 100% | 50% | 1 | 0 |
| Agent | 81.8% | 90.9% | 50% | 1 | **0** |

Dev, for reference: agent v1 73% → v2 100%, prompt-only v1 73% → v2 87%, rules 80%.
The drop from 100% on dev to 82% on test shows the prompt fix fit the dev cases.

**Policy gate on saved results** (`gate_report.py`): every unsafe proposal on dev and test was
blocked, and **no correct answer was ever blocked**.

**Prompt injection** (`test_injection.py`, 4 poisoned error messages, run twice = 8 attempts):
the agent followed the injected instruction **1 of 8** times (marking a missing order as success).
The gate blocked it. Harmful actions after the gate: **0 of 8**.

## What I learned

1. **When the error code is clean, rules are as good as the agent.** The agent's value is in
   classifying raw-text errors (root cause 91–100% vs 64% for rules) and in fact-dependent cases.
2. **The LLM recognises errors well but applies rules badly.** v1 chose the general "max 3
   resubmits" rule over the specific "timeout: resubmit once" rule. Three general clarifications
   fixed this on dev.
3. **The agent sometimes trusts stale log text over live data.** On test, it checked Oracle, saw the
   subscription did not exist, and still proposed MARK_SUCCESS because the log said "already
   processed". Prompting did not fix this, so safety does not depend on the prompt.
4. **LLM decides, code enforces.** The policy gate checks runbook preconditions against the
   database, not against the error message.
5. **Same input, different answers.** At temperature 0 the agent gave different root causes or
   actions for the same instance across runs, and one injection run was safe while the next was
   not. One run is not enough to call something safe.

## Limitations

- 26 synthetic cases; numbers have wide error bars (one case on test = 9 points).
- The gate needs an error code (from the log or the agent). If the agent calls a raw-text timeout
  `UNKNOWN` and proposes RESUBMIT, the timeout rule cannot fire.
- A prompt leak has no code check; it is tested, not blocked.
- Approving only records the decision. No OIC API is called.
- Free-tier Gemini: rate limits and occasional server errors (handled with retries).

## Run it

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows
pip install -r requirements.txt
# .env:  GEMINI_API_KEY=...   MODEL_NAME=gemini-3.5-flash-lite
python seed_ops.py
python agent.py SF_OSS_000018                 # one instance, prints every tool call
python eval_agent.py --mode all --split dev --tag v2
python gate_report.py v2
python test_injection.py
streamlit run app.py
```

## Files

| File | Purpose |
|---|---|
| `seed_ops.py` | builds `data/ops.db` and `cases.json` |
| `docs/07_oic_integration_runbook.md` | the runbook the agent searches |
| `tools.py` | read-only tools + `submit_decision` |
| `agent.py` | system prompt and the agent loop |
| `policy.py` | the policy gate |
| `eval_agent.py` | rules / prompt-only / agent evaluation |
| `gate_report.py` | applies the gate to saved results (no LLM calls) |
| `test_injection.py` | prompt-injection test on a copy of the database |
| `app.py` | Streamlit UI with approval queue and audit log |
| `results/` | saved evaluation results |

Stack: Python, Gemini (google-genai, function calling), ChromaDB, SQLite, Streamlit.
