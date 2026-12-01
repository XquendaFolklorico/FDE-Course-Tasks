# Evidence

All runs used `claude-haiku-5-5` on 2026-11-30.

| File | What it shows |
|---|---|
| `session_restart_transcript.txt` | **Sessions (R3).** A new claim entered on the command line is saved to `inbox/` and reviewed (`needs_info`: no receipt). Follow-up #1 follows. Then a **full restart**: no app process is running, and only the saved session id in `state/sessions.json` remains. Follow-up #2 brings new facts (the receipt arrived), so the agent amends the claim, re-runs the checks, and the decision becomes `approve` $38.50 (revision 2). Follow-up #3 shows the agent still knows the claim, the first decision and the current one. Every step is a separate Python process. |
| `session_demo.sh` | The script that produced the transcript (`bash evidence/session_demo.sh`). |
| `tool_call_trace_CLM-3010.txt` | **Tool-call trace (R2)** for one claim: every call in order with its arguments and results (`python -m expense_app trace CLM-3010`). |
| `audit_log_CLM-3010.jsonl` | The same claim as recorded by the **audit hooks** (PreToolUse + PostToolUse) in `state/audit.jsonl`. |
| `unseen_claims/` | Six extra claims that are not in `data/claims.json`: unknown employee, unsupported currency, a different injection, business class plus the monthly cap, equipment over $1,000, software filed as equipment. All six got the expected outcome. |

**Live guardrail events during the batch run.** The `reply_guard` hook blocked two drafts:

- CLM-3007's draft named the internal flag `duplicate`.
- CLM-5004's draft named another employee (the claimant's manager).

In both cases the agent rewrote the reply and saved a compliant version. You can see this in `state/audit.jsonl` (`"event": "blocked"`) and in the batch output.
