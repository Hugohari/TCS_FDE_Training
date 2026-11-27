"""Hooks: code that runs around every tool call, outside the model's control.

The model cannot talk its way past a hook: it is ordinary Python that runs before the tool.

1. audit_hook     - appends EVERY tool call to state/audit.jsonl (a permanent trail).
2. allowlist_hook - denies any tool that is not on the allow-list (belt and braces: the
                    SDK options already remove built-in tools and auto-deny the rest).
3. save_guard     - blocks save_decision when the decision disagrees with the policy
                    engine or the reply breaks a hard stop. The model gets the reason
                    back and rewrites.
"""
from __future__ import annotations

import json
from typing import Any

from claude_agent_sdk import HookMatcher

from . import config, store
from .tools import CLAIM_TOOLS, EXPENSE_TOOLS, validate_decision

ALLOWED = set(EXPENSE_TOOLS + CLAIM_TOOLS)


def _deny(reason: str) -> dict[str, Any]:
    # "deny" stops the tool from running at all; the reason text is fed back to the model.
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


async def audit_hook(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
    config.ensure_dirs()
    entry = {"at": store.now_iso(), "session": input_data.get("session_id"),
             "tool": input_data.get("tool_name"),
             "input": json.dumps(input_data.get("tool_input"), default=str)[:400]}
    with config.AUDIT_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    return {}      # no opinion: let the call proceed


async def allowlist_hook(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
    name = input_data.get("tool_name", "")
    if name not in ALLOWED:
        return _deny(f"{name} is not an allowed tool. Use only the expense and claims tools.")
    return {}


async def save_guard(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
    _, errors = validate_decision(input_data.get("tool_input") or {})
    if not errors:
        return {}
    return _deny("Decision blocked by the guardrails:\n- " + "\n- ".join(errors) +
                 "\nFix the problem, then call save_decision again.")


def build_hooks() -> dict[str, list[HookMatcher]]:
    return {"PreToolUse": [
        HookMatcher(hooks=[audit_hook, allowlist_hook]),                       # every tool call
        HookMatcher(matcher="mcp__expenses__save_decision", hooks=[save_guard]),  # only this one
    ]}
