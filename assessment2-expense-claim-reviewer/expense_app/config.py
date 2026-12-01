"""Paths, environment and limits, in one place.

Every other module imports its locations and settings from here, so moving the
data or changing the model never means hunting through code.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# --------------------------------------------------------------- locations
APP_DIR = Path(__file__).resolve().parent          # .../solution/expense_app
SOLUTION_DIR = APP_DIR.parent                      # .../solution

# The Agent SDK only sees real environment variables; it does not read .env.
# load_dotenv never overrides a variable that is already set.
load_dotenv(SOLUTION_DIR / ".env")

# Starter data shipped with the assessment (policy, KB, employees, ...).
# Bundled ./data is used when present (self-contained submission), else ../data.
_BUNDLED = SOLUTION_DIR / "data"
DATA = Path(os.environ.get("EXPENSE_DATA_DIR") or (_BUNDLED if _BUNDLED.exists() else SOLUTION_DIR.parent / "data"))
POLICY_FILE = DATA / "expense_policy.md"
KB_DIR = DATA / "kb"
EMPLOYEES_FILE = DATA / "employees.json"
PAST_CLAIMS_FILE = DATA / "past_claims.json"
FX_FILE = DATA / "fx_rates.json"
SAMPLE_CLAIMS_FILE = DATA / "claims.json"

# --------------------------------------------------------------- runtime files
# Everything the app writes lives under HOME (default: the solution folder).
# Tests point EXPENSE_HOME at a temp folder so they never touch real data.
HOME = Path(os.environ.get("EXPENSE_HOME") or SOLUTION_DIR)
INBOX = HOME / "inbox"                 # one JSON file per submitted claim
OUTBOX = HOME / "outbox"               # decision (.json) + draft reply (.reply.md)
STATE = HOME / "state"                 # sessions, audit log, traces, analysis
SESSIONS_FILE = STATE / "sessions.json"        # claim id -> SDK session id
AUDIT_FILE = STATE / "audit.jsonl"             # every tool call, from the hook
TRACES = STATE / "traces"                      # per-claim tool-call trace
ANALYSIS = STATE / "analysis"                  # per-claim results of the code checks
CHATS = STATE / "chats"                        # per-claim follow-up transcript (for display)
RESULTS = SOLUTION_DIR / "results"             # deliverable copy of the outbox

# --------------------------------------------------------------- model + limits
MODEL = os.environ.get("EXPENSE_MODEL") or "claude-sonnet-5-5"
EFFORT = os.environ.get("EXPENSE_EFFORT") or None          # e.g. "medium"; None = model default
MAX_TURNS = int(os.environ.get("EXPENSE_MAX_TURNS") or 40)
MAX_BUDGET_USD = float(os.environ.get("EXPENSE_MAX_BUDGET_USD") or 1.00)   # per agent run


def ensure_dirs() -> None:
    """Create the runtime folders if they do not exist yet. Safe to call repeatedly."""
    for d in (INBOX, OUTBOX, STATE, TRACES, ANALYSIS, CHATS):
        d.mkdir(parents=True, exist_ok=True)
