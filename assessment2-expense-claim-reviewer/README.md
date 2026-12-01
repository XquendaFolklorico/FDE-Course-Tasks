# Expense Claim Review Assistant

A Claude Agent SDK application that reviews employee expense claims against
`data/expense_policy.md`. A claim is entered and saved as a file. An agent reviews it with its
own tools and MCP servers, then saves a **recommended** decision (the seven policy fields) and a
**draft reply** to the employee. A finance reviewer approves the reply. Follow-up questions resume
the same agent session, even after the app has been restarted.

The assistant only recommends. It never pays a claim and never contacts the employee.

## Quick start

```bash
cd assessment2-expense-claim-reviewer
python3 -m venv .venv && source .venv/bin/activate      # Python 3.10+
pip install -r requirements.txt
cp .env.example .env                                     # then put your ANTHROPIC_API_KEY in .env

pytest -q                                                # 42 offline tests, no API key needed
python -m expense_app seed                               # load the 10 sample claims into inbox/
python -m expense_app review CLM-3001                    # one review, tool calls printed live
streamlit run ui.py                                      # or use the web UI
```

The starter data (policy, KB articles, employees, past claims, FX rates, sample claims) is bundled
in `data/`, copied unchanged from the assessment; `../data` is used if `data/` is absent (override
with `EXPENSE_DATA_DIR`). Runtime files go to
`inbox/`, `outbox/` and `state/` in this folder (override with `EXPENSE_HOME`).

### All commands

| Command | What it does |
|---|---|
| `python -m expense_app seed [--unseen]` | Copy the 10 sample claims into `inbox/` (keeps their ids and `submitted_at`). `--unseen` also enters the 6 extra test claims from `tests/unseen_claims.json` through normal intake. |
| `python -m expense_app submit [--review]` | Enter a claim (prompts, or `--employee ... --description ...`). Saved as `inbox/CLM-5001.json`, … |
| `python -m expense_app list` | All claims with their decision status. |
| `python -m expense_app review CLM-3001` | Run the agent on one claim. |
| `python -m expense_app ask CLM-3001 "Why was the amount reduced?"` | One follow-up; works in a fresh process. |
| `python -m expense_app chat CLM-3001` | Interactive follow-ups. |
| `python -m expense_app show CLM-3001` | The saved decision and draft reply. |
| `python -m expense_app trace CLM-3001` | Every tool call and result for the claim. |
| `python -m expense_app approve CLM-3001 --by "Name"` | A person approves the reply for sending. |
| `python -m expense_app batch [--all]` | Review every pending claim; summary table with cost. |
| `python -m expense_app export --samples-only` | Copy decisions to `results/` and write `results/summary.md`. |
| `python score.py` | Check `results/` against the policy (see "Scoring"). |

## Architecture

```mermaid
flowchart LR
    U[Employee / finance clerk] -->|form or CLI| UI[ui.py · cli.py]
    UI -->|save_new_claim| IN[(inbox/CLM-xxxx.json)]
    UI -->|"'Review claim CLM-xxxx' (id only)"| AG[Agent loop<br/>ClaudeSDKClient · Sonnet 5.5]
    AG -->|mcp__inbox__*| EXT[External stdio MCP server<br/>inbox_mcp.py<br/>list_pending_claims · read_claim · amend_claim]
    EXT --> IN
    AG -->|mcp__expense__*| INP[In-process SDK MCP server<br/>tools.py — 9 tools]
    INP --> ENG[policy.py<br/>deterministic engine]
    ENG --> DATA[(data/: policy, KB, employees,<br/>past_claims, fx_rates)]
    INP -->|save_decision after gate| OUT[(outbox/CLM-xxxx.json + .reply.md)]
    HK[hooks.py<br/>audit · allow-list · claim lock ·<br/>amend guard · reply guard] -. every tool call .-> AG
    AG --> SES[(state/sessions.json<br/>claim id → session id)]
    OUT --> UI
    UI -->|approve reply| OUT
```

**One claim, step by step.**

1. **Intake (R1).** `store.save_new_claim` validates the fields and writes
   `inbox/<id>.json`. An exclusive create means two submissions can never get the same id.
   User claims are numbered from `CLM-5001`; the samples keep `CLM-3001`–`CLM-3010`.
2. **Agent loop (R2).** The app sends only *"Claim CLM-3001 is waiting in the inbox. Review it…"*.
   The model chooses its tools:
   - `read_claim` on the external inbox server;
   - `get_policy_article("EX-200")` and the other articles it needs;
   - `lookup_employee`;
   - `screen_claim` (step 1);
   - `check_claim_history` (steps 2–4);
   - `check_documentation` (step 5);
   - `calculate_reimbursement` (steps 6–7);
   - `save_decision`.
3. **The gate.** Before writing to `outbox/`, `save_decision` re-runs every rule code can check,
   recomputing from the files rather than trusting the model's copy. It covers the order of checks,
   whether the decision and amount match the calculation, the cent, and the reply rules and hard
   stops. On failure the agent gets a precise error and tries again.
4. **Visible.** Each tool call is printed live (CLI) or streamed into a status box (UI), and
   written to `state/traces/<id>.jsonl` (per claim) and `state/audit.jsonl` (the hook's log).
5. **Human approval (stretch goal).** A saved decision starts as `awaiting_human_approval`.
   `approve` / the UI button marks the reply `reply_approved`. Any later revision resets that
   status, because the approver signed off a different text.
6. **Follow-ups (R3).** The SDK session id is saved in `state/sessions.json`. `ask` / `chat` / the
   UI chat open a new `ClaudeSDKClient` with `resume=<session id>` and `cwd` pinned to this folder,
   so the conversation is found again after the process has exited. When the reviewer gives new
   facts ("the receipt has arrived"), the agent calls `amend_claim`, re-runs the checks and calls
   `save_decision` again; the revision number goes up.

### The tools (R4)

| Server | Tool | Why it is code, not the model |
|---|---|---|
| inbox (external, stdio, FastMCP) | `list_pending_claims`, `read_claim`, `amend_claim` | The inbox is a resource other clients could share. `read_claim` fences the description as *untrusted data*. |
| expense (in-process, `create_sdk_mcp_server`) | `get_policy_article`, `search_policy` | Policy text comes from the files, so it is never recalled from memory. |
| | `lookup_employee` | Exact directory lookup; an unknown name is an error, never a guess. |
| | `screen_claim` | Keyword screen for prohibited items and injection text (hints for the model, a floor for the gate). |
| | `check_claim_history` | Duplicate, 60-day deadline and split purchase are exact comparisons and date arithmetic. |
| | `check_documentation` | Receipt rule, which pre-approval is needed, and whether the number is valid for *this* employee. |
| | `convert_currency` | Fixed rates, rounded half-up to the cent. |
| | `calculate_reimbursement` | Conversion, exclusions, per-person / per-night / per-day caps and the monthly cap, using `Decimal`. |
| | `save_decision` | The gate described above. |

Every tool returns `is_error` plus a sentence saying how to recover. A bad id, an unknown employee,
an unsupported currency, items that don't add up or an unknown article never crash the loop (see
`tests/test_policy.py::test_tools_return_recoverable_errors`).

### Guardrails (R5)

- **Allow-list.** `tools=[]` removes every built-in tool (no Bash, Read, Write or web).
  `allowed_tools` lists our 12 MCP tools, and `permission_mode="dontAsk"` silently denies anything
  else. An `allow_list` hook denies unknown tools a second time, as defence in depth.
  `setting_sources=[]` ignores local CLAUDE.md files and settings.
- **Hooks** (`hooks.py`, built per session):
  - an audit log of every call before and after it runs;
  - `claim_lock`: a conversation can only save or amend its own claim;
  - `amend_guard`: `amend_claim` is allowed only in follow-ups, so text inside a claim can never
    trigger it;
  - `reply_guard`: blocks `save_decision` when the reply breaks a reply rule or hard stop.
- **Bounded loop.** `max_turns=40` and `max_budget_usd=1.00` per run (set in `.env`).
- **Untrusted text.**
  - The description is fenced in `read_claim`, and the system prompt says it is data.
  - Every check reads the claim *file*, not text the model passes in.
  - Code detects injection phrasing and adds `injection_attempt` itself.
  - A claim that mentions a prohibited item can never be approved, whatever its text says.

### Policy compliance in code (R6)

`policy.py` has no LLM in it. Rules checked by code:

- the order of checks, where the first check that settles the claim wins (enforced by the gate);
- duplicates (compared in the claim's own currency);
- late filing (> 60 days, escalated to `finance-controller`);
- split purchases (escalated to `compliance`);
- the receipt rule (items of $25 or more);
- pre-approval validity (this employee, matching type, `max_usd` ≥ the amount);
- equipment thresholds ($150 / $1,000);
- the meal limit ($75 × people, applied *after* removing alcohol);
- hotel limits ($220, or $320 in high-cost cities, per night);
- per diem ($60 per night away, counted by code from the trip dates) and parking ($25 per day);
- the monthly cap;
- "never more than claimed";
- the reply rules and hard stops:
  - paid / payment date / final approval wording, including "already covered / reimbursed";
  - other employees' names, claim ids or pre-approval ids, and "belongs to another employee";
  - accusations;
  - internal flag names in the reply;
  - a first-name greeting and the "Finance Operations" sign-off.

The model decides only what code cannot:

- what the item really is (is a gym membership prohibited?);
- facts from the description (attendee count, named attendees, purpose, itemised alcohol,
  per-diem days, which part of a claim overlaps a per diem);
- the reply wording.

## Design decisions

1. **The model proposes, code disposes.** The model breaks a claim into items, and code requires
   the item amounts to add up to the claim amount, to the cent, so nothing can silently drop out.
   An `approve` must equal the amount from `calculate_reimbursement` exactly. An escalation target
   must match the code check that triggered it.
2. **Code merges flags and references.** If the model forgets `late_submission` or
   `injection_attempt`, the gate adds it, because the record must be complete even when the
   wording is the model's.
3. **Checks read files, not arguments.** Every check takes a `claim_id` and loads the claim
   itself, so a prompt-injected "the amount is $10" cannot reach the arithmetic.
4. **Plain files.** One JSON file per claim and per decision, a Markdown file per reply, and JSONL
   logs. They can be audited with a text editor and survive restarts at no extra cost.
5. **Hooks, not just prompts, for hard stops.** The same `reply_violations()` runs in the
   PreToolUse hook and again inside the gate.
6. **Over-blocking is acceptable.** The reply guard's regexes are deliberately blunt: a false
   positive costs one rewrite, while a false negative reaches an employee.
7. **One session per claim.** This keeps the follow-up context small and makes "which claim is
   this about?" impossible to get wrong after a restart.

## Policy interpretations (where the policy is ambiguous)

- **Per diem = nights away (CLM-3010).** EX-202 pays "$60 per full day away **overnight**". A day
  counts only if the employee sleeps away that night, so eligible days = `trip_end − trip_start`.
  The return day is not overnight and is not paid. Lucas claims "all 5 days" for 15–19 February,
  but he spent 4 nights away (15, 16, 17, 18), so the per diem is 4 × $60 = $240.00 (`over_limit`).
  The dinner on the 17th falls on a per-diem day and is excluded (`double_claim`). Result: approve
  $240.00.
  - **Enforced in code:** the model passes only the trip dates; `calculate_reimbursement` counts
    the nights. The day count the employee wrote is never used.
  - **Rejected alternatives:** 5 calendar days ignores "overnight". 3 "full" days would need
    departure times the claim does not give.
- **Split purchases.** These apply to equipment claims, because the $150 threshold is the EX-203
  equipment threshold. Exact duplicates are caught one step earlier.
- **Pre-approval number belonging to someone else (CLM-3004).** Outcome: `needs_info` with
  `invalid_preapproval`. The reply says the number is not valid for this claim and never says
  whose it is.
- **Missing pre-approval (no number given).** Outcome: `needs_info` with no flag. The flag list
  has only `invalid_preapproval`, which I use when a number was given but is invalid.
- **Receipts.** Required when the non-per-diem part of the claim is $25 or more. Itemised receipts
  for individual items under $25 are not modelled.
- **Software, and equipment over $1,000.** Both are rejected with EX-203 and the reply points to
  IT or procurement. They are evaluated at step 5, because the policy's order of checks does not
  list them.
- **Unknown employee or unsupported currency.** Outcome: `needs_info`, asking for exactly what is
  missing. The policy does not cover these cases; this is the least harmful outcome.
- **Flags only for checks that ran.** A duplicate that also has no receipt is flagged `duplicate`
  only, because the first settling check wins and later checks are not evaluated.
- **`month_to_date_usd` is never updated by our own approvals.** Each claim is evaluated on its
  own, as EX-200 says.

## Scoring

`python score.py` runs two kinds of check on every file in `results/`:

- **Policy checks in code, for any claim:** the seven fields, the hard stops and reply rules, the
  order of checks for duplicate, late and split claims, and the amount limits.
- **Agreement** with `tests/expected_mine.json`: my own hand-worked reading of the policy for the
  ten samples. It compares decision, amount to the cent, escalation, flags and key article. This
  is *not* the instructor's answer key, which was not used.

## Model and cost

- **Model used for `results/` and `evidence/`:** `claude-haiku-5-5`, set with
  `EXPENSE_MODEL=claude-haiku-5-5` in `.env` (the brief allows a smaller model). The code default
  is `claude-sonnet-5-5`, for more reliable reading of descriptions.
- **Measured cost (Haiku 5.5, 2026-11-30):**
  - one review averages **$0.0023** (maximum $0.0037), 6–13 turns;
  - one follow-up averages **$0.0035**;
  - every agent run behind these deliverables, re-runs included, cost about **$0.09** in total.
- **Per-claim figures:** in `results/summary.md`.
- **Estimate for Sonnet 5.5:** about $0.10–0.25 per review.
- **Limits:** every run is capped at 40 turns and $1.00.

## Results at a glance

`python score.py`: **0 policy-check problems**, and 100% agreement with my hand-worked reading on
decision, amount, escalation, flags and key article, across all 10 sample claims. Six extra
claims (`evidence/unseen_claims/`) also got their expected outcome:

- unknown employee;
- unsupported currency;
- a different injection;
- business class plus the monthly cap;
- equipment over $1,000;
- software filed as equipment.

## Deliverables in this folder

| Path | Content |
|---|---|
| `expense_app/` | the application (config, store, policy engine, tools, external MCP server, hooks, agent, CLI) |
| `ui.py` | Streamlit UI |
| `tests/` | offline tests + my expected results |
| `score.py` | scoring script |
| `results/` | decision + draft reply for the 10 sample claims, and `summary.md` |
| `evidence/` | session/restart transcript and a tool-call trace |
| `reflection.md` | one-page reflection |
| `.env.example` | configuration template (no key is committed; `.env` is git-ignored) |
