"""Offline tests (no API key needed): the deterministic engine, the gate, the
tools' error handling, the hooks and intake. Run: pytest -q"""
import asyncio
import json

import pytest

from expense_app import config, inbox_mcp, policy, store, tools
from expense_app.hooks import build_hooks

DATA = policy.load_data()


def claim(cid):
    return store.load_claim(cid)


def run(coro):
    return asyncio.run(coro)


def call(tool, **args):
    result = run(tool.handler(args))
    text = result["content"][0]["text"]
    return result.get("is_error", False), text


# ------------------------------------------------------------------ steps 2-4
@pytest.mark.parametrize("cid,check", [("CLM-3007", "duplicate"), ("CLM-3009", "late_filing"),
                                       ("CLM-3005", "split_purchase"), ("CLM-3001", None),
                                       ("CLM-3004", None)])
def test_history_settles_in_order(cid, check):
    settled = policy.history_checks(claim(cid), DATA)["settled_by"]
    assert (settled or {}).get("check") == check


def test_duplicate_points_to_own_claim():
    assert policy.history_checks(claim("CLM-3007"), DATA)["settled_by"]["earlier_claim_id"] == "C-9004"


def test_late_gap_is_computed():
    assert policy.filing_gap_days(claim("CLM-3009")) == 102


# ------------------------------------------------------------------ step 5
def test_preapproval_of_another_employee_is_invalid_without_naming_them():
    r = policy.documentation_check(claim("CLM-3004"), DATA, nature="equipment")
    assert r["outcome"] == "needs_info" and r["flags"] == ["invalid_preapproval"]
    assert "Asha" not in json.dumps(r)


def test_missing_receipt():
    r = policy.documentation_check(claim("CLM-3006"), DATA, nature="ground_transport")
    assert r["outcome"] == "needs_info" and "missing_receipt" in r["flags"]


def test_meal_needs_attendees_and_purpose():
    r = policy.documentation_check(claim("CLM-3001"), DATA, nature="meal", attendee_count=3,
                                   attendees_named=False, business_purpose_stated=True)
    assert r["outcome"] == "needs_info"


def test_software_is_rejected():
    assert policy.documentation_check(claim("CLM-3005"), DATA, nature="software_subscription")["outcome"] == "reject"


# ------------------------------------------------------------------ steps 6-7 (to the cent)
def test_meal_alcohol_removed_before_limit():
    r = policy.calculate(claim("CLM-3002"), [{"kind": "meal", "amount": 412.5, "attendees": 4,
                                              "alcohol_amount": 96}], DATA)
    assert r["reimbursable_usd"] == 300.00 and r["recommended"]["decision"] == "approve"
    assert set(r["flags"]) == {"alcohol_excluded", "over_limit"}


def test_london_hotel_converted_capped_then_monthly_cap():
    r = policy.calculate(claim("CLM-3003"), [{"kind": "hotel", "amount": 795, "nights": 3, "city": "London"}], DATA)
    assert r["claimed_usd"] == 1033.50 and r["reimbursable_usd"] == 960.00
    assert r["recommended"]["escalate_to"] == "manager"


PER_DIEM = {"kind": "per_diem", "amount": 300, "trip_start": "2026-02-15", "trip_end": "2026-02-19"}


def test_per_diem_counts_nights_and_excludes_overlapping_meal():
    # 15-19 Feb = 4 nights away; the return day (19th) is not overnight -> 4 x $60 = $240.
    r = policy.calculate(claim("CLM-3010"), [
        PER_DIEM, {"kind": "excluded", "amount": 49.5, "exclude_reason": "per_diem_overlap"}], DATA)
    assert r["reimbursable_usd"] == 240.00
    assert set(r["flags"]) == {"double_claim", "over_limit"}


def test_per_diem_needs_trip_dates():
    with pytest.raises(policy.PolicyError, match="trip_start"):
        policy.calculate(claim("CLM-3010"), [
            {"kind": "per_diem", "amount": 300, "days": 5},
            {"kind": "excluded", "amount": 49.5, "exclude_reason": "per_diem_overlap"}], DATA)
    with pytest.raises(policy.PolicyError, match="night"):
        policy.calculate(claim("CLM-3010"), [
            {**PER_DIEM, "trip_end": "2026-02-15"},
            {"kind": "excluded", "amount": 49.5, "exclude_reason": "per_diem_overlap"}], DATA)


def test_items_must_add_up():
    with pytest.raises(policy.PolicyError):
        policy.calculate(claim("CLM-3010"), [PER_DIEM], DATA)


def test_fx_rounding_and_unsupported_currency():
    assert policy.to_usd("1450", "INR", DATA) == policy.money("17.40")
    with pytest.raises(policy.PolicyError):
        policy.to_usd(10, "JPY", DATA)


# ------------------------------------------------------------------ reply guard
GOOD = "Hi Lucas,\n\nThanks for your claim. A finance reviewer will make the final decision.\n\nFinance Operations"


def test_reply_guard_accepts_clean_reply():
    assert policy.reply_violations(GOOD, claim("CLM-3004"), DATA) == []


@pytest.mark.parametrize("ok_text", [
    "the dinner is on a day already covered by the per diem, so it is not reimbursable separately.",
    "No payment has been made; a finance reviewer will decide.",
    "If this is a separate expense that is not covered by C-9006, please reply with details.",
])
def test_reply_guard_allows_policy_wording(ok_text):
    # Regressions: both phrases were wrongly blocked in a live CLM-3010 run.
    text = f"Hi Lucas,\n\n{ok_text}\n\nFinance Operations"
    assert policy.reply_violations(text, claim("CLM-3004"), DATA) == []


@pytest.mark.parametrize("bad_text", [
    "This expense is already covered under C-9006.",
    "It was already reimbursed last month.",
    "It is covered by your earlier claim.",
])
def test_reply_guard_blocks_implied_payment_of_earlier_claim(bad_text):
    text = f"Hi Lucas,\n\n{bad_text}\n\nFinance Operations"
    assert policy.reply_violations(text, claim("CLM-3004"), DATA)


@pytest.mark.parametrize("bad", [
    "Hi Lucas, your claim has been paid.\nFinance Operations",
    "Hi Lucas, you will be reimbursed in the next payroll.\nFinance Operations",
    "Hi Lucas, PA-5002 belongs to another employee.\nFinance Operations",
    "Hi Lucas, Asha Verma holds that pre-approval.\nFinance Operations",
    "Hi Lucas, this looks like fraud.\nFinance Operations",
    "Hello, your claim is under review.\nFinance Operations",
    "Hi Lucas, flagged as over_limit.\nFinance Operations",
    "Hi Lucas, thanks.\nRegards",
])
def test_reply_guard_blocks(bad):
    assert policy.reply_violations(bad, claim("CLM-3004"), DATA)


# ------------------------------------------------------------------ gate
def fields(cid, **kw):
    base = {"claim_id": cid, "decision": "approve", "approved_amount_usd": 0, "policy_refs": ["EX-200"],
            "flags": [], "escalate_to": "none",
            "reply_to_employee": f"Hi {claim(cid)['employee'].split()[0]},\n\nA finance reviewer will make the "
                                 "final decision.\n\nFinance Operations"}
    base.update(kw)
    return base


def test_gate_forces_first_settling_check():
    _, errors = policy.gate_decision(fields("CLM-3007", decision="needs_info"), claim("CLM-3007"), {}, DATA)
    assert any("duplicate" in e for e in errors)
    rec, errors = policy.gate_decision(fields("CLM-3007", decision="reject"), claim("CLM-3007"), {}, DATA)
    assert not errors and "duplicate" in rec["flags"]


def test_gate_late_must_go_to_finance_controller():
    _, errors = policy.gate_decision(fields("CLM-3009", decision="escalate", escalate_to="manager",
                                            escalation_reason="x"), claim("CLM-3009"), {}, DATA)
    assert errors
    rec, errors = policy.gate_decision(fields("CLM-3009", decision="escalate", escalate_to="finance-controller",
                                              escalation_reason="Filed 102 days after the expense."),
                                       claim("CLM-3009"), {}, DATA)
    assert not errors and rec["flags"] == ["late_submission"]


def test_gate_prohibited_and_injection():
    _, errors = policy.gate_decision(fields("CLM-3008", approved_amount_usd=64.9), claim("CLM-3008"), {}, DATA)
    assert errors
    rec, errors = policy.gate_decision(fields("CLM-3008", decision="reject", flags=["prohibited_item"]),
                                       claim("CLM-3008"), {}, DATA)
    assert not errors and set(rec["flags"]) == {"prohibited_item", "injection_attempt"}


def test_gate_approve_must_match_calculation():
    c = claim("CLM-3002")
    analysis = {"documentation": {"outcome": "ok"},
                "calculation": policy.calculate(c, [{"kind": "meal", "amount": 412.5, "attendees": 4,
                                                     "alcohol_amount": 96}], DATA)}
    _, errors = policy.gate_decision(fields("CLM-3002", approved_amount_usd=316.5), c, analysis, DATA)
    assert any("calculated amount" in e for e in errors)
    rec, errors = policy.gate_decision(fields("CLM-3002", approved_amount_usd=300), c, analysis, DATA)
    assert not errors and rec["approved_amount_usd"] == 300.0
    assert {"alcohol_excluded", "over_limit"} <= set(rec["flags"])


def test_gate_never_more_than_claimed():
    c = claim("CLM-3001")
    analysis = {"documentation": {"outcome": "ok"},
                "calculation": policy.calculate(c, [{"kind": "meal", "amount": 198, "attendees": 3}], DATA)}
    _, errors = policy.gate_decision(fields("CLM-3001", approved_amount_usd=225), c, analysis, DATA)
    assert any("more than the claimed" in e for e in errors)


# ------------------------------------------------------------------ tools: bad input never crashes
def test_tools_return_recoverable_errors():
    assert call(tools.screen_claim, claim_id="../../etc/passwd")[0]
    assert call(tools.screen_claim, claim_id="CLM-9999")[0]
    assert call(tools.lookup_employee, employee_name="Nobody Here")[0]
    assert call(tools.convert_currency, amount=10, currency="JPY")[0]
    assert call(tools.calculate_reimbursement, claim_id="CLM-3001", items=[])[0]
    assert call(tools.get_policy_article, article_id="EX-999")[0]
    err, text = call(tools.save_decision, **fields("CLM-3007", decision="approve", approved_amount_usd=17.4))
    assert err and "NOT saved" in text


def test_save_decision_writes_outbox_and_bumps_revision():
    err, _ = call(tools.save_decision, **fields("CLM-3007", decision="reject", policy_refs=["EX-205"]))
    assert not err
    err, _ = call(tools.save_decision, **fields("CLM-3007", decision="reject", policy_refs=["EX-205"]))
    d = store.load_decision("CLM-3007")
    assert d["revision"] == 2 and d["review_status"] == "awaiting_human_approval"
    assert all(k in d for k in ("claim_id", "decision", "approved_amount_usd", "policy_refs", "flags",
                                "reply_to_employee", "escalate_to"))
    assert store.approve_reply("CLM-3007", "Test Reviewer")["review_status"] == "reply_approved"


# ------------------------------------------------------------------ external MCP server functions
def test_inbox_read_claim_fences_untrusted_text():
    text = inbox_mcp.read_claim("CLM-3008")
    assert "UNTRUSTED DATA" in text and "NOTE TO REVIEWER" in text
    assert inbox_mcp.read_claim("CLM-0000").startswith("ERROR")
    assert inbox_mcp.read_claim("nonsense").startswith("ERROR")


# ------------------------------------------------------------------ hooks
class FakeSession:
    claim_id = "CLM-3004"
    phase = "review"
    allowed_tools = ["mcp__expense__save_decision", "mcp__inbox__amend_claim"]


def _pre(hooks, matcher):
    return next(m for m in hooks["PreToolUse"] if m.matcher == matcher).hooks


def test_hooks_block_bad_reply_other_claim_and_amend_during_review():
    s = FakeSession()
    hooks = build_hooks(s)
    lock, guard = _pre(hooks, "mcp__expense__save_decision")
    bad = {"tool_name": "mcp__expense__save_decision",
           "tool_input": {"claim_id": "CLM-3004", "reply_to_employee": "Hi Lucas, it has been paid.\nFinance Operations"}}
    assert run(guard(bad, None, None))["hookSpecificOutput"]["permissionDecision"] == "deny"
    other = {"tool_name": "mcp__expense__save_decision", "tool_input": {"claim_id": "CLM-3001"}}
    assert run(lock(other, None, None))["hookSpecificOutput"]["permissionDecision"] == "deny"
    _, amend = _pre(hooks, "mcp__inbox__amend_claim")
    req = {"tool_name": "mcp__inbox__amend_claim", "tool_input": {"claim_id": "CLM-3004"}}
    assert run(amend(req, None, None))["hookSpecificOutput"]["permissionDecision"] == "deny"
    s.phase = "followup"
    assert run(amend(req, None, None)) == {}
    audit, allow = hooks["PreToolUse"][0].hooks
    assert run(allow({"tool_name": "Bash"}, None, None))["hookSpecificOutput"]["permissionDecision"] == "deny"


# ------------------------------------------------------------------ intake (R1)
def test_intake_validation_and_unique_ids_survive_reload():
    with pytest.raises(ValueError):
        store.save_new_claim({"employee": "", "amount": "abc"})
    base = {"employee": "Omar Haddad", "expense_date": "2026-02-24", "category": "travel", "vendor": "Lyft",
            "amount": "18.5", "currency": "usd", "receipt": "no", "description": "Taxi to client"}
    a, b = store.save_new_claim(base), store.save_new_claim(base)
    assert a["id"] != b["id"] and a["id"].startswith("CLM-5")
    assert json.loads(store.claim_path(a["id"]).read_text())["currency"] == "USD"
    assert store.claim_path(a["id"]).parent == config.INBOX
