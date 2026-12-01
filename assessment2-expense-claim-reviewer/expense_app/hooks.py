"""Hooks: Python that runs around every tool call, outside the model's control.

A prompt asks the model to behave; a hook makes it. Hooks are built per session
(closures over the session), so they know which claim is being reviewed and
whether this is the first review or a follow-up.

PreToolUse
  1. audit         - every call is appended to state/audit.jsonl (and the claim's trace)
  2. allow_list    - anything outside our own tools is denied (defence in depth behind tools=[])
  3. claim_lock    - save_decision / amend_claim may only touch the claim under review
  4. amend_guard   - amend_claim only in follow-ups (new facts from the finance reviewer),
                     never during the first review (so claim text cannot trigger it)
  5. reply_guard   - save_decision is blocked if the reply breaks a reply rule or hard stop
PostToolUse
  6. audit_result  - whether each call succeeded, plus a short preview of the result
"""
from __future__ import annotations

import json
from typing import Any, Protocol

from claude_agent_sdk import HookMatcher

from . import config, policy, store

SAVE = "mcp__expense__save_decision"
AMEND = "mcp__inbox__amend_claim"


class SessionLike(Protocol):
    claim_id: str
    phase: str              # "review" or "followup"
    allowed_tools: list[str]


def deny(reason: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def _preview(value: Any, limit: int = 600) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def build_hooks(session: SessionLike) -> dict[str, list[HookMatcher]]:

    async def audit(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        config.ensure_dirs()
        store.append_jsonl(config.AUDIT_FILE, {
            "at": store.now_iso(), "event": "pre", "claim_id": session.claim_id, "phase": session.phase,
            "session_id": input_data.get("session_id"), "tool_use_id": tool_use_id,
            "tool": input_data.get("tool_name"), "input": _preview(input_data.get("tool_input"))})
        return {}

    async def allow_list(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        if input_data.get("tool_name") not in session.allowed_tools:
            return deny(f"Tool {input_data.get('tool_name')} is not allowed for the expense reviewer.")
        return {}

    async def claim_lock(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        target = str((input_data.get("tool_input") or {}).get("claim_id", "")).strip().upper()
        if target != session.claim_id:
            return deny(f"This conversation is about {session.claim_id} only; {target or 'no claim id'} "
                        "cannot be changed from here.")
        return {}

    async def amend_guard(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        if session.phase != "followup":
            return deny("amend_claim is only for new facts from the finance reviewer in a follow-up. "
                        "During a review, the claim file is the only source of facts.")
        return {}

    async def reply_guard(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        claim = store.load_claim(session.claim_id)
        if claim is None:
            return {}
        reply = str((input_data.get("tool_input") or {}).get("reply_to_employee", ""))
        problems = policy.reply_violations(reply, claim, policy.load_data())
        if problems:
            store.append_jsonl(config.AUDIT_FILE, {"at": store.now_iso(), "event": "blocked",
                                                   "claim_id": session.claim_id, "tool": SAVE,
                                                   "reason": problems})
            return deny("Reply blocked by the reply rules / hard stops: " + "; ".join(problems) +
                        ". Rewrite reply_to_employee and call save_decision again.")
        return {}

    async def audit_result(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        response = input_data.get("tool_response")
        text = _preview(response, 300)
        store.append_jsonl(config.AUDIT_FILE, {
            "at": store.now_iso(), "event": "post", "claim_id": session.claim_id,
            "tool_use_id": tool_use_id, "tool": input_data.get("tool_name"),
            "error": "ERROR:" in text or '"is_error": true' in text, "result": text})
        return {}

    return {
        "PreToolUse": [
            HookMatcher(hooks=[audit, allow_list]),                  # no matcher = every tool
            HookMatcher(matcher=SAVE, hooks=[claim_lock, reply_guard]),
            HookMatcher(matcher=AMEND, hooks=[claim_lock, amend_guard]),
        ],
        "PostToolUse": [HookMatcher(hooks=[audit_result])],
    }
