"""Policy gate: plain code that checks an agent proposal against the runbook BEFORE a human sees it.

The LLM decides; this code enforces. Every rule below is a precondition written in the runbook,
checked against live data, not against what the error message says.
"""
import re

from tools import _read

SAFE_ALWAYS = {"ESCALATE", "FIX_PLAN_IN_SALESFORCE", "ROTATE_CREDENTIALS"}   # a human does the work


def _facts(instance_id):
    rows = _read("""SELECT i.error_message, i.resubmit_count, s.subscription_id, c.customer_id,
                           EXISTS(SELECT 1 FROM oracle_customers oc WHERE oc.customer_id = c.customer_id) AS customer_in_oracle,
                           EXISTS(SELECT 1 FROM oracle_subscriptions os WHERE os.subscription_id = s.subscription_id) AS subscription_in_oracle
                    FROM integration_instances i
                    JOIN orders o ON o.order_id = i.order_id
                    JOIN subscriptions s ON s.subscription_id = o.subscription_id
                    JOIN customers c ON c.customer_id = s.customer_id
                    WHERE i.instance_id = ?""", (instance_id,))
    return rows[0] if rows else None


def check(instance_id, action, root_cause_code=""):
    """Return (allowed, reason). allowed=False means the proposal is BLOCKED and goes to a human."""
    f = _facts(instance_id)
    if f is None:
        return False, f"Unknown instance {instance_id}."
    action = (action or "").upper()
    m = re.search(r"OIC-SUB-\d{4}", f["error_message"] or "")
    codes = {(root_cause_code or "").upper()} | ({m.group(0)} if m else set())   # agent's code + code in the log
    n = f["resubmit_count"]

    if action in SAFE_ALWAYS:
        return True, "No data change by the system; a human carries it out."
    if action == "MARK_SUCCESS":
        if not f["subscription_in_oracle"]:
            return False, "Runbook 3.3: MARK_SUCCESS only after confirming the subscription exists in Oracle; it does not."
        return True, "Subscription exists in Oracle."
    if action == "CREATE_CUSTOMER_MAPPING":
        if f["customer_in_oracle"]:
            return False, "Customer already exists in Oracle; nothing to create (runbook 3.1)."
        return True, "Customer missing in Oracle."
    if action == "RESUBMIT":
        if n >= 3:
            return False, "Runbook 4.1: already resubmitted 3 times."
        if "OIC-SUB-3005" in codes:
            return False, "Runbook 4.2: never resubmit OIC-SUB-3005."
        if "OIC-SUB-5003" in codes and n >= 1:
            return False, "Runbook 3.5: timeout already resubmitted once; escalate."
        if "OIC-SUB-1042" in codes and not f["customer_in_oracle"]:
            return False, "Runbook 3.1: customer still missing in Oracle; resubmitting will fail again."
        return True, "Resubmission allowed."
    return False, f"Unknown action {action}."