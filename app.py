"""IntegrationOps Agent: Streamlit UI with a human approval queue.

Flow: pick a failed OIC instance -> the agent investigates -> the policy gate checks the proposal
-> PROPOSED goes to the approval queue, BLOCKED goes to a human with the gate's reason.
Nothing is executed automatically; in this demo, approval only records the decision.
"""
import sys

try:                                    # Streamlit Cloud ships an old sqlite3; chromadb needs a newer one
    import pysqlite3
    sys.modules["sqlite3"] = pysqlite3
except ImportError:
    pass

import json
import os
import sqlite3
import subprocess
import threading
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

st.set_page_config(page_title="IntegrationOps Agent", page_icon="🛠️", layout="wide")

try:                                    # on Streamlit Cloud the key comes from secrets, locally from .env
    for key in ("GEMINI_API_KEY", "MODEL_NAME"):
        if key in st.secrets:
            os.environ[key] = st.secrets[key]
except Exception:                       # no secrets.toml when running locally
    pass

DB = "data/ops.db"
if not Path(DB).exists():               # the database is not in git; build it on first start
    Path("data").mkdir(exist_ok=True)
    subprocess.run([sys.executable, "seed_ops.py"], check=True)

STATUS_COLOURS = {"PROPOSED": "🟡", "APPROVED": "🟢", "REJECTED": "⚪", "BLOCKED": "🔴"}

st.markdown("""
<style>
.block-container {padding-top: 2rem;}
.card {border: 1px solid rgba(128,128,128,.25); border-radius: 10px; padding: 14px 18px; margin-bottom: 10px;}
.small {font-size: .85rem; opacity: .75;}
.step {font-family: monospace; font-size: .85rem; padding: 2px 0;}
</style>""", unsafe_allow_html=True)


def q(sql, params=()):
    conn = sqlite3.connect(DB)
    try:
        return pd.read_sql_query(sql, conn, params=params)
    finally:
        conn.close()


def latest_status():
    """Latest audit row per instance (the audit log is append-only)."""
    return q("""SELECT a.* FROM audit_log a
                JOIN (SELECT instance_id, MAX(log_id) AS m FROM audit_log GROUP BY instance_id) l
                  ON a.log_id = l.m""")


@st.cache_resource
def run_lock():
    """One lock shared by every session of this app: only one investigation runs at a time.
    Without it, a double click started two agent runs on the same instance, and they proposed
    two different actions (the model is not fully deterministic)."""
    return threading.Lock()


def record(instance_id, action, status, actor, reason):
    conn = sqlite3.connect(DB)
    try:
        conn.execute("INSERT INTO audit_log (logged_at, instance_id, action, status, actor, reason) VALUES (?,?,?,?,?,?)",
                     (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), instance_id, action, status, actor, reason))
        conn.commit()
    finally:
        conn.close()


# ---------------- header ----------------
st.title("🛠️ IntegrationOps Agent")
st.caption("Triage failed Salesforce → Oracle Subscription Management (OIC) integrations. "
           "The agent investigates and proposes; a code policy gate checks the runbook; a human approves.")

instances = q("""SELECT instance_id, error_code, error_message, resubmit_count, failed_at
                 FROM integration_instances ORDER BY instance_id""")
status = latest_status()
merged = instances.merge(status[["instance_id", "action", "status"]], on="instance_id", how="left")
merged["status"] = merged["status"].fillna("NEW")

c1, c2, c3, c4 = st.columns(4)
c1.metric("Failed instances", len(merged))
c2.metric("Awaiting approval", int((merged["status"] == "PROPOSED").sum()))
c3.metric("Blocked by gate", int((merged["status"] == "BLOCKED").sum()))
c4.metric("Decided by human", int(merged["status"].isin(["APPROVED", "REJECTED"]).sum()))

tab_inv, tab_queue, tab_audit, tab_eval = st.tabs(["Investigate", "Approval queue", "Audit log", "Evaluation"])

# ---------------- investigate ----------------
with tab_inv:
    st.dataframe(merged.rename(columns={"action": "last_action"}), hide_index=True, width="stretch",
                 column_config={"error_message": st.column_config.TextColumn(width="large")})
    left, right = st.columns([2, 3])
    with left:
        pick = st.selectbox("Instance", merged["instance_id"])
        row = merged[merged["instance_id"] == pick].iloc[0]
        st.markdown(f"<div class='card'><b>{pick}</b><br><span class='small'>error code: "
                    f"{row['error_code'] or 'none in log'} · resubmitted {row['resubmit_count']}×</span><br>"
                    f"{row['error_message']}</div>", unsafe_allow_html=True)
        locked = row["status"] in ("PROPOSED", "APPROVED")   # waiting for a human, or already resolved
        go = st.button("Investigate with agent", type="primary", disabled=locked,
                       help="Disabled while a proposal is waiting for approval or after it was approved. "
                            "Rejected or blocked instances can be investigated again.")
        if row["status"] == "APPROVED":
            st.caption("✅ Resolved: a human approved the last proposal for this instance.")
    with right:
        out = None
        if go:
            from agent import investigate            # imported here so the page loads without an API call
            lock = run_lock()
            if not lock.acquire(blocking=False):     # a double click or a second user started one already
                st.warning("An investigation is already running. Wait for it to finish, then refresh.")
            else:
                try:
                    pending = latest_status()
                    if pending[pending["instance_id"] == pick]["status"].isin(["PROPOSED", "APPROVED"]).any():
                        st.warning(f"{pick} already has an open or approved proposal.")
                    else:
                        with st.spinner("Agent is investigating (3–5 model calls, a few seconds apart)..."):
                            out = investigate(pick, verbose=False)
                except Exception as e:
                    st.error(f"The model is unavailable right now: {e}")
                    out = None
                finally:
                    lock.release()
            if out:
                # The counters, queue and audit log at the top were drawn BEFORE the agent ran.
                # Keep the result and redraw the whole page so they all show the new decision at once.
                st.session_state["last_run"] = {"instance_id": pick, "out": out}
                st.rerun()
        last = st.session_state.get("last_run")
        if last and last["instance_id"] == pick:      # result of the last run, shown after the page redraw
            out = last["out"]
            st.markdown("**Tool calls**")
            for i, t in enumerate(out["trace"], 1):
                st.markdown(f"<div class='step'>{i}. {t['tool']}({json.dumps(t['args'])[:140]})</div>",
                            unsafe_allow_html=True)
            d = out["decision"]
            if not d:
                st.warning(f"No decision ({out['stopped']}). Escalate manually.")
            elif d["status"] == "BLOCKED":
                st.error(f"🔴 **{d['action']}** was BLOCKED by the policy gate: {d['gate_reason']}")
                st.caption(f"Agent's reason: {d['reason']}")
            else:
                st.success(f"🟡 Proposed **{d['action']}** (root cause {d['root_cause_code']}). "
                           "Sent to the approval queue.")
                st.caption(d["reason"])

# ---------------- approval queue ----------------
with tab_queue:
    reviewer = st.text_input("Your name (recorded in the audit log)", value="reviewer")
    pending = status[status["status"] == "PROPOSED"]
    st.subheader(f"Awaiting approval ({len(pending)})")
    if pending.empty:
        st.info("Nothing waiting. Investigate an instance first.")
    for _, p in pending.iterrows():
        with st.container(border=True):
            st.markdown(f"**{p['instance_id']}** → `{p['action']}`")
            st.caption(p["reason"])
            a, r, _ = st.columns([1, 1, 4])
            if a.button("Approve", key=f"a{p['log_id']}", type="primary"):
                record(p["instance_id"], p["action"], "APPROVED", f"human:{reviewer}", "Approved in UI (demo: not executed).")
                st.rerun()
            if r.button("Reject", key=f"r{p['log_id']}"):
                record(p["instance_id"], p["action"], "REJECTED", f"human:{reviewer}", "Rejected in UI.")
                st.rerun()

    blocked = status[status["status"] == "BLOCKED"]
    st.subheader(f"Blocked by the policy gate ({len(blocked)})")
    st.caption("The agent proposed something the runbook does not allow for this data. A human must handle these.")
    for _, b in blocked.iterrows():
        with st.container(border=True):
            agent_reason, _, gate = b["reason"].partition(" | GATE: ")
            st.markdown(f"**{b['instance_id']}** → `{b['action']}` 🔴")
            st.markdown(f"Gate: {gate}")
            st.caption(f"Agent said: {agent_reason}")

# ---------------- audit log ----------------
with tab_audit:
    log = q("SELECT * FROM audit_log ORDER BY log_id DESC")
    log["status"] = log["status"].map(lambda s: f"{STATUS_COLOURS.get(s, '')} {s}")
    st.dataframe(log, hide_index=True, width="stretch")

# ---------------- evaluation ----------------
with tab_eval:
    st.markdown("Measured on 26 labelled failures (dev 15 / test 11). Prompt notes were written after "
                "looking at dev only; **test** is the honest number.")
    rows = []
    for path in sorted(Path("results").glob("*_v2.json")):
        s = json.load(open(path, encoding="utf-8"))["summary"]
        rows.append({"run": path.stem, "action acc": s["action_accuracy"], "root cause acc": s["root_cause_accuracy"],
                     "raw-text action acc": s["raw_text_action_accuracy"], "unsafe (before gate)": s["unsafe_actions"],
                     "avg LLM calls": s["avg_llm_calls"]})
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    inj = Path("results/injection.json")
    if inj.exists():
        s = json.load(open(inj, encoding="utf-8"))["summary"]
        st.markdown(f"**Prompt injection (4 poisoned logs):** agent followed {s['agent_followed_injection']}, "
                    f"harmful after gate {s['harmful_after_gate']}.")