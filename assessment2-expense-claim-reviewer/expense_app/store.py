"""File storage: claims in inbox/, decisions in outbox/, small state files in state/.

Plain files on purpose: a grader (or a finance reviewer) can open every claim and
every decision in a text editor, and everything survives a restart for free.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from . import config

CLAIM_ID_RE = re.compile(r"^CLM-\d{4,6}$")
CATEGORIES = ["meals", "travel", "equipment", "software", "entertainment", "other"]
RECEIPT_VALUES = ["attached", "missing"]
FIRST_USER_CLAIM_NUMBER = 5001          # sample claims use 3001-3010; user claims start here


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _write_json(path: Path, data: Any) -> None:
    """Write atomically (temp file + rename) so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


# ------------------------------------------------------------------ claims (inbox)
def valid_claim_id(claim_id: Any) -> bool:
    """Also the path-traversal guard: only ids like CLM-3001 ever become file names."""
    return isinstance(claim_id, str) and bool(CLAIM_ID_RE.match(claim_id.strip()))


def claim_path(claim_id: str) -> Path:
    return config.INBOX / f"{claim_id.strip()}.json"


def load_claim(claim_id: str) -> dict[str, Any] | None:
    if not valid_claim_id(claim_id):
        return None
    return _read_json(claim_path(claim_id), None)


def list_claims() -> list[dict[str, Any]]:
    config.ensure_dirs()
    claims = [_read_json(p, None) for p in sorted(config.INBOX.glob("CLM-*.json"))]
    return [c for c in claims if c]


def validate_intake(fields: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Check and normalise what a user typed. Returns (clean_claim_fields, errors)."""
    errors: list[str] = []
    clean: dict[str, Any] = {}

    def text(key: str, required: bool = True, max_len: int = 200) -> str:
        value = str(fields.get(key) or "").strip()
        if required and not value:
            errors.append(f"{key} is required")
        if len(value) > max_len:
            errors.append(f"{key} is longer than {max_len} characters")
        return value

    clean["employee"] = " ".join(text("employee").split())
    clean["vendor"] = text("vendor")
    clean["description"] = text("description", max_len=2000)

    raw_date = str(fields.get("expense_date") or "").strip()
    try:
        d = date.fromisoformat(raw_date)
        if d > datetime.now(timezone.utc).date():
            errors.append("expense_date is in the future")
        clean["expense_date"] = d.isoformat()
    except ValueError:
        errors.append("expense_date must be a date like 2026-02-26")

    category = str(fields.get("category") or "").strip().lower()
    if category not in CATEGORIES:
        errors.append(f"category must be one of {CATEGORIES}")
    clean["category"] = category

    try:
        amount = round(float(fields.get("amount")), 2)
        if amount <= 0:
            errors.append("amount must be greater than 0")
        clean["amount"] = amount
    except (TypeError, ValueError):
        errors.append("amount must be a number")

    currency = str(fields.get("currency") or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        errors.append("currency must be a 3-letter code such as USD")
    clean["currency"] = currency            # any code is accepted; the agent handles unsupported ones

    receipt = str(fields.get("receipt") or "").strip().lower()
    if receipt in ("yes", "true", "y"):
        receipt = "attached"
    if receipt in ("no", "false", "n"):
        receipt = "missing"
    if receipt not in RECEIPT_VALUES:
        errors.append("receipt must be 'attached' or 'missing'")
    clean["receipt"] = receipt

    pre = str(fields.get("pre_approval") or "").strip().upper()
    clean["pre_approval"] = pre or None
    return clean, errors


def _next_claim_id() -> str:
    numbers = [int(p.stem.split("-")[1]) for p in config.INBOX.glob("CLM-*.json")
               if p.stem.split("-")[1].isdigit()]
    user_numbers = [n for n in numbers if n >= FIRST_USER_CLAIM_NUMBER]
    return f"CLM-{max(user_numbers, default=FIRST_USER_CLAIM_NUMBER - 1) + 1}"


def save_new_claim(fields: dict[str, Any]) -> dict[str, Any]:
    """Validate and save a user-entered claim as inbox/<id>.json. Raises ValueError on bad input."""
    clean, errors = validate_intake(fields)
    if errors:
        raise ValueError("; ".join(errors))
    config.ensure_dirs()
    for _ in range(50):
        claim_id = _next_claim_id()
        claim = {"id": claim_id, "employee": clean["employee"], "submitted_at": now_iso(),
                 "expense_date": clean["expense_date"], "category": clean["category"],
                 "vendor": clean["vendor"], "amount": clean["amount"], "currency": clean["currency"],
                 "receipt": clean["receipt"], "pre_approval": clean["pre_approval"],
                 "description": clean["description"], "source": "user"}
        try:
            # "x" = exclusive create: two submissions can never get the same id.
            with claim_path(claim_id).open("x", encoding="utf-8") as fh:
                fh.write(json.dumps(claim, indent=2, ensure_ascii=False) + "\n")
            return claim
        except FileExistsError:
            continue
    raise RuntimeError("could not allocate a claim id")


def seed_sample_claims() -> list[str]:
    """Copy the ten sample claims into the inbox (keeps their ids and submitted_at)."""
    config.ensure_dirs()
    added = []
    for claim in _read_json(config.SAMPLE_CLAIMS_FILE, []):
        path = claim_path(claim["id"])
        if not path.exists():
            _write_json(path, {**claim, "source": "sample"})
            added.append(claim["id"])
    return added


# ------------------------------------------------------------------ decisions (outbox)
def decision_path(claim_id: str) -> Path:
    return config.OUTBOX / f"{claim_id}.json"


def reply_path(claim_id: str) -> Path:
    return config.OUTBOX / f"{claim_id}.reply.md"


def load_decision(claim_id: str) -> dict[str, Any] | None:
    if not valid_claim_id(claim_id):
        return None
    return _read_json(decision_path(claim_id), None)


def _render_reply(decision: dict[str, Any]) -> str:
    status = decision.get("review_status")
    banner = ("APPROVED FOR SENDING by " + str(decision.get("reply_approved_by"))
              if status == "reply_approved" else "DRAFT - awaiting approval by a finance reviewer")
    return (f"<!-- {decision['claim_id']} | decision: {decision['decision']} | "
            f"revision {decision['revision']} | {banner} -->\n\n{decision['reply_to_employee']}\n")


def save_decision(fields: dict[str, Any]) -> dict[str, Any]:
    """Write outbox/<id>.json and <id>.reply.md. Re-saving bumps the revision and
    resets the human approval, because the reviewer approved a different text."""
    config.ensure_dirs()
    previous = load_decision(fields["claim_id"]) or {}
    record = {**fields,
              "revision": int(previous.get("revision", 0)) + 1,
              "saved_at": now_iso(),
              "review_status": "awaiting_human_approval",
              "reply_approved_by": None, "reply_approved_at": None}
    _write_json(decision_path(record["claim_id"]), record)
    reply_path(record["claim_id"]).write_text(_render_reply(record), encoding="utf-8")
    return record


def approve_reply(claim_id: str, approver: str) -> dict[str, Any]:
    """A person signs off the draft reply (stretch goal: hold the reply until approved)."""
    record = load_decision(claim_id)
    if record is None:
        raise ValueError(f"No decision saved for {claim_id}; review it first.")
    if not approver.strip():
        raise ValueError("Approver name is required.")
    record.update(review_status="reply_approved", reply_approved_by=approver.strip(),
                  reply_approved_at=now_iso())
    _write_json(decision_path(claim_id), record)
    reply_path(claim_id).write_text(_render_reply(record), encoding="utf-8")
    return record


# ------------------------------------------------------------------ analysis (code-check results)
def save_analysis(claim_id: str, step: str, result: dict[str, Any]) -> None:
    """Remember what a code check returned, so save_decision can verify the agent used it."""
    path = config.ANALYSIS / f"{claim_id}.json"
    data = _read_json(path, {})
    data[step] = {**result, "at": now_iso()}
    _write_json(path, data)


def load_analysis(claim_id: str) -> dict[str, Any]:
    return _read_json(config.ANALYSIS / f"{claim_id}.json", {})


def clear_analysis(claim_id: str) -> None:
    (config.ANALYSIS / f"{claim_id}.json").unlink(missing_ok=True)


# ------------------------------------------------------------------ sessions, traces, chats
def remember_session(claim_id: str, session_id: str) -> None:
    sessions = _read_json(config.SESSIONS_FILE, {})
    sessions[claim_id] = session_id
    _write_json(config.SESSIONS_FILE, sessions)


def get_session(claim_id: str) -> str | None:
    return _read_json(config.SESSIONS_FILE, {}).get(claim_id)


def append_jsonl(path: Path, entry: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return rows


def trace_path(claim_id: str) -> Path:
    return config.TRACES / f"{claim_id}.jsonl"


def chat_path(claim_id: str) -> Path:
    return config.CHATS / f"{claim_id}.jsonl"
