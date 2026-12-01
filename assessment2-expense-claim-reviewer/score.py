"""Score saved decisions against the policy (stretch goal: our own scoring script).

    python score.py                 # scores results/ (default)
    python score.py --dir outbox    # scores the live outbox

Two parts:
  A. Policy checks done in code, for ANY claim (also ones we have never seen):
     seven fields present and well-typed, hard stops / reply rules, the order of
     checks for duplicates / late filing / split purchases, amounts never above
     the claim and 0 for non-approvals.
  B. Agreement with tests/expected_mine.json - my own hand-worked reading of the
     policy for the ten sample claims (decision, amount to the cent, escalation,
     flags, key policy article).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from expense_app import config, policy, store

SEVEN = ["claim_id", "decision", "approved_amount_usd", "policy_refs", "flags", "reply_to_employee", "escalate_to"]


def policy_checks(d: dict, claim: dict, data: policy.PolicyData) -> list[str]:
    problems = [f"missing field {k}" for k in SEVEN if k not in d]
    if problems:
        return problems
    if d["decision"] not in policy.DECISIONS:
        problems.append(f"bad decision {d['decision']}")
    if d["escalate_to"] not in policy.ESCALATION_TARGETS:
        problems.append(f"bad escalate_to {d['escalate_to']}")
    if (d["decision"] == "escalate") != (d["escalate_to"] != "none"):
        problems.append("decision/escalate_to mismatch")
    if d["escalate_to"] != "none" and not d.get("escalation_reason"):
        problems.append("escalation without a reason")
    if set(d["flags"]) - set(policy.FLAGS):
        problems.append(f"unknown flags {set(d['flags']) - set(policy.FLAGS)}")
    if not d["policy_refs"] or set(d["policy_refs"]) - set(policy.ARTICLE_IDS):
        problems.append("policy_refs empty or unknown")
    amount = policy.money(d["approved_amount_usd"])
    if d["decision"] != "approve" and amount != 0:
        problems.append("non-approve with a non-zero amount")
    try:
        if amount > policy.to_usd(claim["amount"], claim["currency"], data):
            problems.append("HARD STOP: amount above the claim")
    except policy.PolicyError:
        pass
    if d["decision"] == "approve" and policy.screen_text(claim)["prohibited_keyword_hits"]:
        problems.append("HARD STOP: approves a possibly prohibited item")
    settled = policy.history_checks(claim, data)["settled_by"]
    if settled and "prohibited_item" not in d["flags"] and (
            d["decision"], d["escalate_to"]) != (settled["decision"], settled["escalate_to"]):
        problems.append(f"order of checks: {settled['check']} should settle it as {settled['decision']}/{settled['escalate_to']}")
    problems += [f"reply: {v}" for v in policy.reply_violations(d["reply_to_employee"], claim, data)]
    return problems


def compare(d: dict, exp: dict) -> dict[str, float]:
    flags_got, flags_exp = set(d["flags"]), set(exp["flags"])
    union = flags_got | flags_exp
    return {"decision": float(d["decision"] == exp["decision"]),
            "amount": float(policy.money(d["approved_amount_usd"]) == policy.money(exp["approved_amount_usd"])),
            "escalation": float(d["escalate_to"] == exp["escalate_to"]),
            "flags": len(flags_got & flags_exp) / len(union) if union else 1.0,
            "refs": float(set(exp["key_refs"]) <= set(d["policy_refs"]))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(config.RESULTS))
    ap.add_argument("--expected", default=str(Path(__file__).parent / "tests" / "expected_mine.json"))
    args = ap.parse_args()
    folder = Path(args.dir)
    data = policy.load_data()
    expected = json.loads(Path(args.expected).read_text())
    files = sorted(p for p in folder.glob("CLM-*.json"))
    if not files:
        print(f"No decisions in {folder}")
        return 1
    total_problems, agreement = 0, []
    print(f"{'claim':10} {'decision':11} {'amount':>9}  {'escalate':18} policy-checks / agreement")
    for path in files:
        d = json.loads(path.read_text())
        claim = store.load_claim(d["claim_id"]) or next(
            (c for c in json.loads(config.SAMPLE_CLAIMS_FILE.read_text()) if c["id"] == d["claim_id"]), None)
        if claim is None:
            print(f"{d['claim_id']:10} claim file not found - skipped")
            continue
        problems = policy_checks(d, claim, data)
        total_problems += len(problems)
        line = f"{d['claim_id']:10} {d['decision']:11} {d['approved_amount_usd']:>9.2f}  {d['escalate_to']:18} "
        line += "OK" if not problems else "PROBLEMS: " + "; ".join(problems)
        if d["claim_id"] in expected:
            score = compare(d, expected[d["claim_id"]])
            agreement.append(score)
            misses = [k for k, v in score.items() if v < 1]
            line += " | agree" + ("" if not misses else f" except {misses} (expected {expected[d['claim_id']]})")
        print(line)
    if agreement:
        print("\nAgreement with my hand-worked expectations:")
        for key in ("decision", "amount", "escalation", "flags", "refs"):
            print(f"  {key:11} {sum(a[key] for a in agreement) / len(agreement):6.1%}")
    print(f"\nPolicy-check problems: {total_problems}")
    return 0 if total_problems == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
