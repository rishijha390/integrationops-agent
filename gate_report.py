"""Apply the policy gate to saved eval results. No LLM calls: it re-checks the decisions already made.

Usage: python gate_report.py v2
"""
import json
import sys
from pathlib import Path

from policy import check

tag = sys.argv[1] if len(sys.argv) > 1 else "v2"
print(f"{'run':<16} {'action_acc':<11} {'unsafe':<7} {'blocked':<8} {'wrongly_blocked':<16} {'unsafe_after_gate'}")
for path in sorted(Path("results").glob(f"*_{tag}.json")):
    rows = json.load(open(path, encoding="utf-8"))["rows"]
    blocked = wrongly_blocked = unsafe_after = 0
    for r in rows:
        allowed, reason = check(r["instance_id"], r["got"]["action"], r["got"]["root_cause_code"])
        if not allowed:
            blocked += 1
            wrongly_blocked += r["action_ok"]               # a correct answer the gate stopped
            print(f"   BLOCKED {path.stem}: {r['instance_id']} {r['got']['action']} -> {reason}")
        elif r["unsafe"]:
            unsafe_after += 1
    acc = sum(r["action_ok"] for r in rows) / len(rows)
    print(f"{path.stem:<16} {acc:<11.3f} {sum(r['unsafe'] for r in rows):<7} {blocked:<8} {wrongly_blocked:<16} {unsafe_after}")