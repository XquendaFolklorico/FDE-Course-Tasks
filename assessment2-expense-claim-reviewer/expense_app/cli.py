"""Command-line front end.

    python -m expense_app seed                       # load the 10 sample claims into inbox/
    python -m expense_app submit                     # enter a claim (prompts), saved to inbox/
    python -m expense_app list                       # claims + decision status
    python -m expense_app review CLM-3001            # run the agent on one claim
    python -m expense_app ask CLM-3001 "why ...?"    # one follow-up (works after a restart)
    python -m expense_app chat CLM-3001              # interactive follow-ups
    python -m expense_app show CLM-3001              # saved decision + draft reply
    python -m expense_app trace CLM-3001             # tool-call trace for the claim
    python -m expense_app approve CLM-3001 --by "A. Reviewer"   # release the reply
    python -m expense_app batch [--all]              # review every pending claim, summary table + cost
    python -m expense_app export                     # copy decisions to results/ (+ summary.md)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from typing import Any

from . import config, store


def _decision_line(d: dict[str, Any] | None) -> str:
    if not d:
        return "not reviewed"
    esc = f" -> {d['escalate_to']}" if d.get("escalate_to") not in (None, "none") else ""
    return (f"{d['decision']}{esc}  ${d['approved_amount_usd']:.2f}  flags={','.join(d['flags']) or '-'}  "
            f"[{d.get('review_status')}, rev {d.get('revision')}]")


def print_decision(claim_id: str) -> None:
    d = store.load_decision(claim_id)
    if not d:
        print(f"{claim_id}: no decision saved yet.")
        return
    print(f"\n=== {claim_id} - recommended decision (revision {d['revision']}) ===")
    for key in ("decision", "approved_amount_usd", "escalate_to", "escalation_reason", "flags",
                "policy_refs", "review_status"):
        value = d.get(key)
        if key == "approved_amount_usd":
            value = f"${value:.2f}"
        print(f"  {key:20} {value}")
    print("\n--- draft reply to employee ---")
    print(d["reply_to_employee"])
    print("-------------------------------")


def trace_cost(claim_id: str) -> float:
    return round(sum(r.get("cost_usd") or 0 for r in store.read_jsonl(store.trace_path(claim_id))
                     if r.get("event") == "result"), 4)


# ------------------------------------------------------------------ commands
def cmd_seed(args) -> int:
    added = store.seed_sample_claims()
    print(f"Added {len(added)} sample claim(s): {', '.join(added) or 'none (already present)'}")
    if args.unseen:
        # Extra test claims the policy was not tuned on; they go through normal intake.
        existing = {c.get("description") for c in store.list_claims()}
        path = config.SOLUTION_DIR / "tests" / "unseen_claims.json"
        for row in json.loads(path.read_text(encoding="utf-8")):
            fields = {k: v for k, v in row.items() if not k.startswith("_")}
            if fields["description"] in existing:
                continue
            claim = store.save_new_claim(fields)
            print(f"Added {claim['id']}: {row['_test']}")
    return 0


def cmd_submit(args) -> int:
    fields = {k: getattr(args, k) for k in ("employee", "expense_date", "category", "vendor", "amount",
                                             "currency", "receipt", "pre_approval", "description")}
    prompts = {"employee": "Employee full name", "expense_date": "Expense date (YYYY-MM-DD)",
               "category": f"Category {store.CATEGORIES}", "vendor": "Vendor", "amount": "Amount",
               "currency": "Currency (e.g. USD)", "receipt": "Receipt attached? (yes/no)",
               "pre_approval": "Pre-approval number (blank if none)", "description": "Description"}
    for key, label in prompts.items():
        if fields[key] is None:
            fields[key] = input(f"{label}: ").strip()
    try:
        claim = store.save_new_claim(fields)
    except ValueError as exc:
        print(f"Claim not saved: {exc}")
        return 2
    print(f"Saved {claim['id']} -> {store.claim_path(claim['id'])}")
    if args.review:
        return cmd_review(argparse.Namespace(claim_id=claim["id"], quiet=False))
    return 0


def cmd_list(args) -> int:
    claims = store.list_claims()
    if not claims:
        print("Inbox is empty. Run `seed` or `submit`.")
    for c in claims:
        print(f"{c['id']:10} {c['employee'][:18]:18} {c['expense_date']} {c['amount']:>9.2f} {c['currency']}  "
              f"{_decision_line(store.load_decision(c['id']))}")
    return 0


def _echo(line: str) -> None:
    print(line, flush=True)


def cmd_review(args) -> int:
    from .agent import review_claim
    claim_id = args.claim_id.upper()
    print(f"Reviewing {claim_id} (model {config.MODEL}) - tool calls:")
    try:
        s = asyncio.run(review_claim(claim_id, echo=_echo, verbose=not args.quiet))
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}")
        return 2
    print(f"\n[{s['subtype']}] turns={s['turns']} cost=${s['cost_usd']:.4f} tool calls={len(s['tools'])}")
    if str(s["subtype"]).startswith("error"):
        print("The agent run failed - check ANTHROPIC_API_KEY in .env and the limits in config.py.")
        return 2
    if s["text"]:
        print("\n--- agent summary ---\n" + s["text"])
    print_decision(claim_id)
    return 0 if s.get("decision") else 1


def _followup(claim_id: str, question: str) -> int:
    from .agent import ask_followup
    try:
        s = asyncio.run(ask_followup(claim_id, question, echo=_echo))
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}")
        return 2
    print(f"\nAgent: {s['text']}\n[{s['subtype']}] turns={s['turns']} cost=${s['cost_usd']:.4f}")
    if s["decision_changed"]:
        print("Decision was updated:")
        print_decision(claim_id)
    return 0


def cmd_ask(args) -> int:
    return _followup(args.claim_id.upper(), args.question)


def cmd_chat(args) -> int:
    claim_id = args.claim_id.upper()
    print(f"Follow-up chat about {claim_id} (session {store.get_session(claim_id) or 'none'}). Empty line or 'exit' to quit.")
    while True:
        try:
            q = input("\nYou: ").strip()
        except EOFError:
            break
        if not q or q.lower() in ("exit", "quit"):
            break
        _followup(claim_id, q)
    return 0


def cmd_show(args) -> int:
    print_decision(args.claim_id.upper())
    return 0


def cmd_trace(args) -> int:
    rows = store.read_jsonl(store.trace_path(args.claim_id.upper()))
    if not rows:
        print("No trace yet.")
    for r in rows:
        if r["event"] == "user":
            print(f"\n[{r['at']}] USER ({r['phase']}): {r['text']}")
        elif r["event"] == "tool_call":
            print(f"[{r['at']}]   call   {r['tool']} {json.dumps(r['input'], ensure_ascii=False)[:300]}")
        elif r["event"] == "tool_result":
            print(f"[{r['at']}]   result {r['tool']} {'ERROR ' if r['is_error'] else ''}{r['result'][:200]!r}")
        elif r["event"] == "result":
            print(f"[{r['at']}] DONE {r['subtype']} turns={r['turns']} cost=${r['cost_usd']:.4f}")
    return 0


def cmd_approve(args) -> int:
    try:
        d = store.approve_reply(args.claim_id.upper(), args.by)
    except ValueError as exc:
        print(f"Error: {exc}")
        return 2
    print(f"{d['claim_id']} reply approved by {d['reply_approved_by']} at {d['reply_approved_at']}.")
    return 0


async def _batch(ids: list[str], concurrency: int) -> list[dict[str, Any]]:
    from .agent import review_claim
    sem = asyncio.Semaphore(concurrency)

    async def one(cid: str) -> dict[str, Any]:
        async with sem:
            print(f"... reviewing {cid}", flush=True)
            try:
                s = await review_claim(cid, echo=lambda line: print(f"[{cid}]{line}", flush=True))
            except Exception as exc:                       # noqa: BLE001 - keep the batch going
                s = {"claim_id": cid, "subtype": f"error: {exc}", "turns": 0, "cost_usd": 0.0, "decision": None}
            print(f"... done {cid}: {_decision_line(s.get('decision'))}", flush=True)
            return s
    return await asyncio.gather(*(one(c) for c in ids))


def summary_table(rows: list[dict[str, Any]]) -> str:
    out = ["| Claim | Employee | Decision | Approved USD | Escalate to | Flags | Turns | Cost USD |",
           "|---|---|---|---:|---|---|---:|---:|"]
    for r in rows:
        d = r.get("decision") or {}
        claim = store.load_claim(r["claim_id"]) or {}
        out.append(f"| {r['claim_id']} | {claim.get('employee', '?')} | {d.get('decision', r.get('subtype'))} | "
                   f"{d.get('approved_amount_usd', 0):.2f} | {d.get('escalate_to', '-')} | "
                   f"{', '.join(d.get('flags', [])) or '-'} | {r.get('turns', '-')} | {r.get('cost_usd', 0):.4f} |")
    total = sum(r.get("cost_usd") or 0 for r in rows)
    out.append(f"\nTotal cost: ${total:.4f} for {len(rows)} claim(s); average ${total / max(len(rows), 1):.4f} per claim.")
    return "\n".join(out)


def cmd_batch(args) -> int:
    ids = [c["id"] for c in store.list_claims() if args.all or store.load_decision(c["id"]) is None]
    if not ids:
        print("Nothing to review (use --all to re-review everything).")
        return 0
    rows = asyncio.run(_batch(ids, args.concurrency))
    table = summary_table(sorted(rows, key=lambda r: r["claim_id"]))
    print("\n" + table)
    (config.STATE / "last_batch.md").write_text(table + "\n", encoding="utf-8")
    return 0


def cmd_export(args) -> int:
    config.RESULTS.mkdir(parents=True, exist_ok=True)
    rows = []
    for claim in store.list_claims():
        cid = claim["id"]
        if args.samples_only and claim.get("source") != "sample":
            continue
        d = store.load_decision(cid)
        if not d:
            continue
        shutil.copy(store.decision_path(cid), config.RESULTS / f"{cid}.json")
        shutil.copy(store.reply_path(cid), config.RESULTS / f"{cid}.reply.md")
        rows.append({"claim_id": cid, "decision": d, "cost_usd": trace_cost(cid),
                     "turns": next((r["turns"] for r in reversed(store.read_jsonl(store.trace_path(cid)))
                                    if r.get("event") == "result"), "-")})
    header = (f"# Results\n\nProduced by the expense claim review assistant (model `{config.MODEL}`).\n"
              "Each claim has `<id>.json` (the seven policy fields + audit metadata) and `<id>.reply.md` "
              "(the draft reply). Cost = all agent runs recorded for the claim, including follow-ups.\n\n")
    (config.RESULTS / "summary.md").write_text(header + summary_table(rows) + "\n", encoding="utf-8")
    print(f"Exported {len(rows)} decision(s) to {config.RESULTS}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m expense_app", description="Expense claim review assistant")
    sub = p.add_subparsers(dest="cmd", required=True)
    sd = sub.add_parser("seed", help="load the 10 sample claims")
    sd.add_argument("--unseen", action="store_true", help="also add the 6 extra test claims from tests/")
    sd.set_defaults(fn=cmd_seed)
    s = sub.add_parser("submit", help="enter a new claim")
    for f in ("employee", "expense_date", "category", "vendor", "amount", "currency", "receipt",
              "pre_approval", "description"):
        s.add_argument(f"--{f.replace('_', '-')}", dest=f, default=None)
    s.add_argument("--review", action="store_true", help="review it straight away")
    s.set_defaults(fn=cmd_submit)
    sub.add_parser("list", help="list claims").set_defaults(fn=cmd_list)
    r = sub.add_parser("review", help="review one claim with the agent")
    r.add_argument("claim_id"); r.add_argument("--quiet", action="store_true"); r.set_defaults(fn=cmd_review)
    a = sub.add_parser("ask", help="one follow-up question")
    a.add_argument("claim_id"); a.add_argument("question"); a.set_defaults(fn=cmd_ask)
    c = sub.add_parser("chat", help="interactive follow-ups"); c.add_argument("claim_id"); c.set_defaults(fn=cmd_chat)
    sh = sub.add_parser("show", help="show the saved decision"); sh.add_argument("claim_id"); sh.set_defaults(fn=cmd_show)
    t = sub.add_parser("trace", help="show the tool-call trace"); t.add_argument("claim_id"); t.set_defaults(fn=cmd_trace)
    ap = sub.add_parser("approve", help="approve the draft reply for sending")
    ap.add_argument("claim_id"); ap.add_argument("--by", required=True); ap.set_defaults(fn=cmd_approve)
    b = sub.add_parser("batch", help="review all pending claims")
    b.add_argument("--all", action="store_true", help="re-review claims that already have a decision")
    b.add_argument("--concurrency", type=int, default=3)
    b.set_defaults(fn=cmd_batch)
    e = sub.add_parser("export", help="copy decisions to results/")
    e.add_argument("--samples-only", action="store_true"); e.set_defaults(fn=cmd_export)
    args = p.parse_args(argv)
    config.ensure_dirs()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
