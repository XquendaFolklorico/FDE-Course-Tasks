"""Streamlit web UI:  streamlit run ui.py

Submit a claim -> it is saved to inbox/ -> run the review (live tool calls) ->
decision card + draft reply -> a person approves the reply -> follow-up chat
(resumes the saved agent session, so it still works after a restart).
"""
from __future__ import annotations

import asyncio
import json
from datetime import date

import streamlit as st

from expense_app import config, store
from expense_app.agent import ask_followup, review_claim
from expense_app.cli import _batch, summary_table

st.set_page_config(page_title="Expense Claim Reviewer", page_icon="🧾", layout="wide")
config.ensure_dirs()

# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.header("Expense Claim Reviewer")
    st.caption(f"Model: `{config.MODEL}` · max {config.MAX_TURNS} turns · max ${config.MAX_BUDGET_USD:.2f} per run")
    st.caption("The assistant only **recommends**. A finance reviewer decides and pays; "
               "no reply is sent until a person approves it.")
    if st.button("Load the 10 sample claims", use_container_width=True):
        added = store.seed_sample_claims()
        st.success(f"Added {len(added)} claim(s)." if added else "Sample claims already loaded.")
    claims = store.list_claims()
    reviewed = sum(1 for c in claims if store.load_decision(c["id"]))
    st.metric("Claims in inbox", len(claims), f"{reviewed} reviewed", delta_color="off")

tab_new, tab_review, tab_batch = st.tabs(["New claim", "Review a claim", "Batch review"])

# ------------------------------------------------------------------ R1 intake
with tab_new:
    st.subheader("Submit an expense claim")
    with st.form("new_claim", clear_on_submit=False):
        c1, c2 = st.columns(2)
        employee = c1.text_input("Employee full name")
        expense_date = c2.date_input("Expense date", value=date.today(), max_value=date.today())
        category = c1.selectbox("Category", store.CATEGORIES)
        vendor = c2.text_input("Vendor")
        amount = c1.number_input("Amount", min_value=0.0, step=0.01, format="%.2f")
        currency = c2.text_input("Currency", value="USD", max_chars=3)
        receipt = c1.radio("Receipt", ["attached", "missing"], horizontal=True)
        pre_approval = c2.text_input("Pre-approval number (optional)")
        description = st.text_area("Description (what, why, who attended)", height=120)
        review_now = st.checkbox("Review it straight away", value=True)
        submitted = st.form_submit_button("Save claim", type="primary")
    if submitted:
        try:
            new = store.save_new_claim({"employee": employee, "expense_date": expense_date.isoformat(),
                                        "category": category, "vendor": vendor, "amount": amount,
                                        "currency": currency, "receipt": receipt,
                                        "pre_approval": pre_approval, "description": description})
            st.success(f"Saved **{new['id']}** to `{store.claim_path(new['id'])}`")
            st.session_state["selected"] = new["id"]
            if review_now:
                st.session_state["auto_review"] = new["id"]
                st.info("Open the **Review a claim** tab to watch the agent.")
        except ValueError as exc:
            st.error(f"Claim not saved: {exc}")


def run_with_progress(label: str, coro_factory):
    """Run an agent call while streaming each tool call into a status box."""
    with st.status(label, expanded=True) as status:
        lines: list[str] = []

        def echo(line: str) -> None:
            lines.append(line)
            status.write(f"`{line.strip()}`")
        try:
            result = asyncio.run(coro_factory(echo))
        except Exception as exc:                     # noqa: BLE001
            status.update(label=f"Failed: {exc}", state="error")
            return None
        status.update(label=f"{label} - done: {result['subtype']}, {result['turns']} turns, "
                            f"${result['cost_usd']:.4f}", state="complete", expanded=False)
        return result


def decision_card(cid: str) -> None:
    d = store.load_decision(cid)
    if not d:
        st.info("No decision yet. Run the review.")
        return
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Recommended decision", d["decision"].replace("_", " "))
    m2.metric("Approved amount (USD)", f"${d['approved_amount_usd']:.2f}")
    m3.metric("Escalate to", d["escalate_to"])
    m4.metric("Revision", d["revision"])
    if d.get("escalation_reason"):
        st.caption(f"Escalation reason: {d['escalation_reason']}")
    st.write("**Flags:** " + (" ".join(f"`{f}`" for f in d["flags"]) or "none")
             + " · **Policy:** " + " ".join(f"`{r}`" for r in d["policy_refs"]))
    st.markdown("**Draft reply to the employee**")
    st.text_area("reply", d["reply_to_employee"], height=220, disabled=True, label_visibility="collapsed",
                 key=f"reply_{cid}_{d['revision']}")
    if d["review_status"] == "reply_approved":
        st.success(f"Reply approved for sending by {d['reply_approved_by']} at {d['reply_approved_at']}.")
    else:
        a1, a2 = st.columns([3, 1])
        who = a1.text_input("Your name (finance reviewer)", key=f"approver_{cid}")
        if a2.button("Approve reply", key=f"approve_{cid}", disabled=not who.strip()):
            store.approve_reply(cid, who)
            st.rerun()
    with st.expander("Saved decision file (JSON)"):
        st.json(d)


# ------------------------------------------------------------------ R2 / R3 review + follow-ups
with tab_review:
    claims = store.list_claims()
    if not claims:
        st.info("The inbox is empty. Submit a claim or load the sample claims (sidebar).")
    else:
        ids = [c["id"] for c in claims]
        default = st.session_state.get("selected")
        index = ids.index(default) if default in ids else 0
        labels = {c["id"]: f"{c['id']} · {c['employee']} · {c['amount']:.2f} {c['currency']} · "
                           f"{(store.load_decision(c['id']) or {}).get('decision', 'pending')}" for c in claims}
        cid = st.selectbox("Claim", ids, index=index, format_func=labels.get)
        st.session_state["selected"] = cid
        claim = store.load_claim(cid)

        left, right = st.columns([2, 3])
        with left:
            st.markdown("**Claim (as saved in the inbox)**")
            st.json({k: v for k, v in claim.items() if k != "description"})
            st.markdown("**Employee description** (untrusted text)")
            st.code(claim.get("description") or "(empty)", language=None, wrap_lines=True)
        with right:
            auto = st.session_state.pop("auto_review", None) == cid
            if st.button("Run review" if not store.load_decision(cid) else "Re-run review", type="primary") or auto:
                res = run_with_progress(f"Reviewing {cid}", lambda echo: review_claim(cid, echo=echo))
                if res and res.get("text"):
                    with st.expander("Agent summary", expanded=False):
                        st.markdown(res["text"])
            decision_card(cid)

        st.divider()
        st.subheader("Follow-up questions")
        session_id = store.get_session(cid)
        st.caption(f"Session `{session_id or 'none yet'}` - saved in state/sessions.json, so this works after a restart.")
        for row in store.read_jsonl(store.chat_path(cid)):
            st.chat_message("user").write(row["question"])
            st.chat_message("assistant").write(row["answer"])
        question = st.chat_input("Ask about this claim, e.g. 'Why was the amount reduced?'",
                                 disabled=session_id is None)
        if question:
            res = run_with_progress("Thinking", lambda echo: ask_followup(cid, question, echo=echo))
            if res and res.get("decision_changed"):
                st.toast("The saved decision was updated.")
            st.rerun()

        with st.expander("Tool-call trace for this claim"):
            for r in store.read_jsonl(store.trace_path(cid)):
                if r["event"] == "user":
                    st.markdown(f"**{r['phase']}:** {r['text']}")
                elif r["event"] == "tool_call":
                    st.code(f"{r['tool']}  {json.dumps(r['input'], ensure_ascii=False)}", language=None,
                            wrap_lines=True)
                elif r["event"] == "tool_result" and r.get("is_error"):
                    st.warning(f"{r['tool']}: {r['result'][:300]}")
                elif r["event"] == "result":
                    st.caption(f"done: {r['subtype']} · {r['turns']} turns · ${r['cost_usd']:.4f}")

# ------------------------------------------------------------------ batch (stretch goal)
with tab_batch:
    st.subheader("Review every pending claim")
    redo = st.checkbox("Also re-review claims that already have a decision")
    if st.button("Run batch", type="primary"):
        todo = [c["id"] for c in store.list_claims() if redo or not store.load_decision(c["id"])]
        if not todo:
            st.info("Nothing pending.")
        else:
            with st.status(f"Reviewing {len(todo)} claim(s)...", expanded=True) as status:
                rows = asyncio.run(_batch(todo, concurrency=3))
                status.update(label="Batch finished", state="complete")
            st.markdown(summary_table(sorted(rows, key=lambda r: r["claim_id"])))
