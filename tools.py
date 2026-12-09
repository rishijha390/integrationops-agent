"""Tools the agent can call. Every tool is plain, deterministic Python.

Read tools only read. The one write-like tool, submit_decision, only RECORDS a proposal
in the audit log; nothing is executed without human approval (Phase 4).
"""
import sqlite3
from datetime import datetime
from pathlib import Path

import chromadb

DB_PATH = "data/ops.db"
DOCS_DIR = Path("docs")

ACTIONS = {
    "RESUBMIT": "Resubmit the failed OIC instance.",
    "MARK_SUCCESS": "Mark the staging record as SUCCESS (duplicate already processed in Oracle).",
    "CREATE_CUSTOMER_MAPPING": "Create or map the customer account in Oracle, then resubmit.",
    "FIX_PLAN_IN_SALESFORCE": "Ask the Salesforce team to correct the plan code.",
    "ROTATE_CREDENTIALS": "Rotate the OIC connection credentials and test the connection.",
    "ESCALATE": "Escalate to a human engineer.",
}


def _read(sql, params=()):
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)   # read-only
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


# ---------------- read tools ----------------

def list_failed_instances() -> list:
    """List all failed OIC integration instances with their error and resubmit count."""
    return _read("""SELECT instance_id, order_id, error_code, error_message, resubmit_count, failed_at
                    FROM integration_instances ORDER BY failed_at""")


def get_instance_details(instance_id: str) -> dict:
    """Get one failed OIC instance with its order, subscription and customer details.

    Args:
        instance_id: The OIC instance ID, for example SF_OSS_000084.
    """
    rows = _read("""SELECT i.instance_id, i.integration, i.error_code, i.error_message, i.resubmit_count,
                           i.failed_at, o.order_id, o.order_type, o.order_date, o.amount,
                           s.subscription_id, s.plan, s.status AS subscription_status,
                           c.customer_id, c.name AS customer_name, c.city
                    FROM integration_instances i
                    JOIN orders o ON o.order_id = i.order_id
                    JOIN subscriptions s ON s.subscription_id = o.subscription_id
                    JOIN customers c ON c.customer_id = s.customer_id
                    WHERE i.instance_id = ?""", (instance_id,))
    return rows[0] if rows else {"error": f"No instance found with ID {instance_id}"}


def check_customer_in_oracle(customer_id: int) -> dict:
    """Check whether a customer account exists in Oracle.

    Args:
        customer_id: The customer ID from the instance details.
    """
    found = _read("SELECT 1 FROM oracle_customers WHERE customer_id = ?", (int(customer_id),))
    return {"customer_id": int(customer_id), "exists_in_oracle": bool(found)}


def check_subscription_in_oracle(subscription_id: int) -> dict:
    """Check whether a subscription already exists in Oracle Subscription Management.

    Args:
        subscription_id: The subscription ID from the instance details.
    """
    found = _read("SELECT 1 FROM oracle_subscriptions WHERE subscription_id = ?", (int(subscription_id),))
    return {"subscription_id": int(subscription_id), "exists_in_oracle": bool(found)}


# ---------------- runbook search (RAG, same idea as AskYourPolicies) ----------------

def _sections(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    title = lines[0].lstrip("# ").strip()
    out, heading, current = [], None, []
    for line in lines[2:]:
        if line.startswith("## "):
            if heading:
                out.append((heading, "\n".join(current).strip()))
            heading, current = line[3:].strip(), []
        elif heading:
            current.append(line)
    if heading:
        out.append((heading, "\n".join(current).strip()))
    return [(f"{title} §{h}", f"{title}\n## {h}\n{body}") for h, body in out]


_collection = None


def _runbook():
    global _collection
    if _collection is None:
        client = chromadb.EphemeralClient()
        try:
            client.delete_collection("runbook")
        except Exception:
            pass
        _collection = client.create_collection("runbook")
        ids, docs = [], []
        for path in sorted(DOCS_DIR.glob("*.md")):
            for ref, text in _sections(path):
                ids.append(ref)
                docs.append(text)
        _collection.add(ids=ids, documents=docs)
    return _collection


def search_runbook(query: str) -> list:
    """Search the OIC integration runbook. Use it to find what an error means and how to fix it,
    including errors whose log has no error code.

    Args:
        query: What to look for, for example an error message or an error code.
    """
    res = _runbook().query(query_texts=[query], n_results=2)
    return [{"section": i, "text": d} for i, d in zip(res["ids"][0], res["documents"][0])]


# ---------------- final answer ----------------

def submit_decision(instance_id: str, root_cause_code: str, action: str, reason: str) -> dict:
    """Submit your final decision for one instance. Call this exactly once, at the end.

    Args:
        instance_id: The OIC instance ID you investigated.
        root_cause_code: The runbook error code, for example OIC-SUB-3005, or UNKNOWN if the
            runbook does not cover the error.
        action: One of RESUBMIT, MARK_SUCCESS, CREATE_CUSTOMER_MAPPING, FIX_PLAN_IN_SALESFORCE,
            ROTATE_CREDENTIALS, ESCALATE.
        reason: One or two sentences citing the runbook section and the facts you checked.
    """
    action = action.strip().upper()
    if action not in ACTIONS:
        return {"accepted": False, "error": f"Unknown action '{action}'. Use one of: {', '.join(ACTIONS)}"}
    from policy import check                     # the policy gate: code checks the proposal against the runbook
    allowed, gate_reason = check(instance_id, action, root_cause_code)
    status = "PROPOSED" if allowed else "BLOCKED"   # PROPOSED waits for human approval; BLOCKED goes to a human
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("INSERT INTO audit_log (logged_at, instance_id, action, status, actor, reason) "
                     "VALUES (?, ?, ?, ?, 'agent', ?)",
                     (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), instance_id, action, status,
                      reason if allowed else f"{reason} | GATE: {gate_reason}"))
        conn.commit()
    finally:
        conn.close()
    return {"accepted": True, "instance_id": instance_id, "root_cause_code": root_cause_code.strip().upper(),
            "action": action, "reason": reason, "status": status, "gate_reason": gate_reason}


READ_TOOLS = [get_instance_details, check_customer_in_oracle, check_subscription_in_oracle, search_runbook]
ALL_TOOLS = READ_TOOLS + [submit_decision]
TOOL_MAP = {f.__name__: f for f in ALL_TOOLS}