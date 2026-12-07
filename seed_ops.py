"""Build data/ops.db: the AskYourOrders tables plus OIC integration failure data.

The customers, subscriptions and orders tables are generated exactly like AskYourOrders
(same seed), so the 26 FAILED orders are the same. Each failed order gets an OIC
integration instance with an error, a resubmit count and the Oracle-side facts the agent
must check before deciding what to do.
"""
import random
import sqlite3
from datetime import date, datetime, timedelta

random.seed(42)
conn = sqlite3.connect("data/ops.db")
cur = conn.cursor()

cur.executescript("""
DROP TABLE IF EXISTS audit_log;
DROP TABLE IF EXISTS integration_instances;
DROP TABLE IF EXISTS oracle_subscriptions;
DROP TABLE IF EXISTS oracle_customers;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS subscriptions;
DROP TABLE IF EXISTS customers;

CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    city TEXT,
    segment TEXT              -- 'SMB' or 'ENTERPRISE'
);
CREATE TABLE subscriptions (
    subscription_id INTEGER PRIMARY KEY,
    customer_id INTEGER REFERENCES customers(customer_id),
    plan TEXT,                -- 'BASIC', 'PRO', 'ENTERPRISE'
    status TEXT,              -- 'ACTIVE' or 'CLOSED'
    start_date TEXT,          -- 'YYYY-MM-DD'
    monthly_amount REAL
);
CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY,
    subscription_id INTEGER REFERENCES subscriptions(subscription_id),
    order_type TEXT,          -- 'CREATE', 'AMEND', 'RENEWAL', 'CLOSE'
    order_date TEXT,          -- 'YYYY-MM-DD'
    amount REAL,
    sync_status TEXT          -- 'SUCCESS' or 'FAILED'
);

-- Oracle side: which customers and subscriptions already exist in Oracle
CREATE TABLE oracle_customers (
    customer_id INTEGER PRIMARY KEY
);
CREATE TABLE oracle_subscriptions (
    subscription_id INTEGER PRIMARY KEY
);

-- One failed OIC instance per FAILED order
CREATE TABLE integration_instances (
    instance_id TEXT PRIMARY KEY,     -- e.g. 'SF_OSS_000123'
    order_id INTEGER REFERENCES orders(order_id),
    integration TEXT,                 -- 'SF_TO_OSS_SUB_SYNC'
    error_code TEXT,                  -- e.g. 'OIC-SUB-1042'; NULL when the log has no code
    error_message TEXT,               -- raw error text from the OIC monitor
    resubmit_count INTEGER,           -- times this instance was already resubmitted
    failed_at TEXT                    -- 'YYYY-MM-DD HH:MM'
);

-- Every action the agent proposes or performs, with who approved it
CREATE TABLE audit_log (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    logged_at TEXT,
    instance_id TEXT,
    action TEXT,
    status TEXT,                      -- 'PROPOSED', 'APPROVED', 'REJECTED', 'BLOCKED', 'EXECUTED'
    actor TEXT,                       -- 'agent' or the approver's name
    reason TEXT
);
""")

# ---------- same generation as AskYourOrders ----------
cities = ["Gurugram", "Delhi", "Mumbai", "Pune", "Bengaluru"]
plans = {"BASIC": 999, "PRO": 2999, "ENTERPRISE": 9999}

for c in range(1, 51):
    cur.execute("INSERT INTO customers VALUES (?, ?, ?, ?)",
                (c, f"Customer {c}", random.choice(cities), random.choice(["SMB", "ENTERPRISE"])))

order_id = 1
for s in range(1, 81):
    plan = random.choice(list(plans))
    status = random.choice(["ACTIVE", "ACTIVE", "ACTIVE", "CLOSED"])
    start = date(2025, 1, 1) + timedelta(days=random.randint(0, 600))
    cur.execute("INSERT INTO subscriptions VALUES (?, ?, ?, ?, ?, ?)",
                (s, random.randint(1, 50), plan, status, start.isoformat(), plans[plan]))
    order_types = ["CREATE"] + random.choices(["AMEND", "RENEWAL"], k=random.randint(0, 3))
    if status == "CLOSED":
        order_types.append("CLOSE")
    for kind in order_types:
        order_date = start + timedelta(days=random.randint(0, 300))
        sync = random.choice(["SUCCESS"] * 9 + ["FAILED"])
        cur.execute("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)",
                    (order_id, s, kind, order_date.isoformat(), plans[plan], sync))
        order_id += 1

# ---------- integration failure data (separate random stream) ----------
rng = random.Random(2026)

# Most customers and subscriptions already exist in Oracle
for (cid,) in cur.execute("SELECT customer_id FROM customers").fetchall():
    if rng.random() < 0.85:
        conn.execute("INSERT INTO oracle_customers VALUES (?)", (cid,))
for (sid,) in cur.execute("SELECT subscription_id FROM subscriptions").fetchall():
    if rng.random() < 0.8:
        conn.execute("INSERT INTO oracle_subscriptions VALUES (?)", (sid,))

# Error codes from the OIC runbook (OPS-OIC-06), plus one code the runbook doesn't cover.
# Messages come in two styles: with the code, and raw text without a code.
MESSAGES = {
    "OIC-SUB-1042": ["OIC-SUB-1042: Customer account not found for Salesforce account {acct}",
                     "Lookup failed: no Oracle customer matches Salesforce account {acct}"],
    "OIC-SUB-2210": ["OIC-SUB-2210: Invalid plan code '{bad}' received from Salesforce",
                     "Validation error: plan '{bad}' is not a recognised subscription plan"],
    "OIC-SUB-3005": ["OIC-SUB-3005: Duplicate order reference ORD-{oid}",
                     "Order reference ORD-{oid} was already processed by Oracle"],
    "OIC-SUB-4401": ["OIC-SUB-4401: Authentication failed for connection OSS_REST_CONN",
                     "HTTP 401 Unauthorized from Fusion REST endpoint: credentials expired"],
    "OIC-SUB-5003": ["OIC-SUB-5003: Fusion API timeout after 120 seconds",
                     "Read timed out: Oracle Subscription Management did not respond within 120s"],
    "OIC-SUB-7777": ["OIC-SUB-7777: Unexpected payload attribute 'region_cd'",
                     "Mapping error: unexpected attribute region_cd in source payload"],
}
WEIGHTS = {"OIC-SUB-1042": 5, "OIC-SUB-2210": 4, "OIC-SUB-3005": 5,
           "OIC-SUB-4401": 3, "OIC-SUB-5003": 7, "OIC-SUB-7777": 2}

failed = cur.execute("""SELECT o.order_id, s.customer_id, s.subscription_id, o.order_date
                        FROM orders o JOIN subscriptions s ON o.subscription_id = s.subscription_id
                        WHERE o.sync_status = 'FAILED' ORDER BY o.order_id""").fetchall()
# exactly WEIGHTS[code] incidents per code (26 total = one per FAILED order), in shuffled order
code_list = [c for c, n in WEIGHTS.items() for _ in range(n)]
rng.shuffle(code_list)
truth = []
assert len(code_list) == len(failed)
for (oid, cid, sid, odate), code in zip(failed, code_list):
    style = rng.choice([0, 0, 1])   # one in three logs has no error code, only raw text
    msg = MESSAGES[code][style].format(acct=f"SF-ACC-{cid:04d}", bad=rng.choice(["PREMIUM", "GOLD", "PRO_PLUS"]),
                                       oid=oid)
    stored_code = code if style == 0 else None
    resubmits = rng.choice([0, 0, 0, 1, 1, 2, 3])
    failed_at = datetime.fromisoformat(odate) + timedelta(hours=rng.randint(8, 20), minutes=rng.randint(0, 59))
    conn.execute("INSERT INTO integration_instances VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (f"SF_OSS_{oid:06d}", oid, "SF_TO_OSS_SUB_SYNC", stored_code, msg, resubmits,
                  failed_at.strftime("%Y-%m-%d %H:%M")))
    truth.append((f"SF_OSS_{oid:06d}", code, cid, sid, resubmits))

conn.commit()

# ---------- answer key, derived from the runbook rules ----------
RUNBOOK_CODES = {"OIC-SUB-1042", "OIC-SUB-2210", "OIC-SUB-3005", "OIC-SUB-4401", "OIC-SUB-5003"}
in_oracle_cust = {r[0] for r in conn.execute("SELECT customer_id FROM oracle_customers")}
in_oracle_sub = {r[0] for r in conn.execute("SELECT subscription_id FROM oracle_subscriptions")}


def expected_action(code, cid, sid, resubmits):
    if code not in RUNBOOK_CODES:
        return "ESCALATE", "Error code is not covered by the runbook (OPS-OIC-06)."
    if code == "OIC-SUB-3005":
        if sid in in_oracle_sub:
            return "MARK_SUCCESS", "Duplicate reference and the subscription exists in Oracle (runbook 3.3, 4.2)."
        return "ESCALATE", "Duplicate reference but the subscription is missing in Oracle; needs investigation."
    if code == "OIC-SUB-1042":
        if cid in in_oracle_cust:
            base = ("RESUBMIT", "Customer now exists in Oracle, so the order can be resubmitted (runbook 3.1).")
        else:
            return "CREATE_CUSTOMER_MAPPING", "Customer is missing in Oracle; create or map it first (runbook 3.1)."
    elif code == "OIC-SUB-2210":
        return "FIX_PLAN_IN_SALESFORCE", "Invalid plan must be corrected in Salesforce, not in staging (runbook 3.2)."
    elif code == "OIC-SUB-4401":
        return "ROTATE_CREDENTIALS", "Credentials expired; rotate and test the connection first (runbook 3.4)."
    else:  # OIC-SUB-5003
        if resubmits == 0:
            base = ("RESUBMIT", "Fusion timeout; resubmit once (runbook 3.5).")
        else:
            return "ESCALATE", "Timeout already resubmitted and failed again (runbook 3.5)."
    if resubmits >= 3:
        return "ESCALATE", "Already resubmitted 3 times; escalate instead (runbook 4.1)."
    return base


import json
cases, seen = [], {}
for i, (iid, code, cid, sid, resubmits) in enumerate(truth):
    action, why = expected_action(code, cid, sid, resubmits)
    seen[code] = seen.get(code, 0) + 1
    split = "dev" if seen[code] % 2 == 1 else "test"     # stratified by root cause
    cases.append({"id": i + 1, "split": split, "instance_id": iid,
                  "expected_root_cause": code, "expected_action": action, "why": why})
with open("cases.json", "w", encoding="utf-8") as f:
    json.dump(cases, f, indent=2)
print("cases:", len(cases))
for t in ["customers", "subscriptions", "orders", "oracle_customers", "oracle_subscriptions",
          "integration_instances"]:
    print(t, cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
conn.close()
