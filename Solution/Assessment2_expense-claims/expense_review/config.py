"""Paths and settings in one place. Imported by every other module.

Nothing here imports the Agent SDK, so the stdio MCP server (a separate process)
can import this cheaply.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent          # .../expense-claims/expense_review
ROOT = APP_DIR.parent                              # .../expense-claims

# The Agent SDK does not read .env files itself; load_dotenv copies them into
# os.environ. A real environment variable always wins over the file.
if (ROOT / ".env").exists():
    load_dotenv(ROOT / ".env")

# ---- read-only business data (the course-provided files) -------------------
DATA = ROOT / "data"
KB_DIR = DATA / "kb"
POLICY_FILE = DATA / "expense_policy.md"
EMPLOYEES_FILE = DATA / "employees.json"
PAST_CLAIMS_FILE = DATA / "past_claims.json"
FX_FILE = DATA / "fx_rates.json"
SAMPLE_CLAIMS = DATA / "claims.json"

# ---- runtime files ----------------------------------------------------------
# inbox/ and outbox/ sit in the project root, as the assessment asks. Set
# EXPENSE_WORKSPACE to move all of them (used by the tests to stay isolated).
WORKSPACE = Path(os.environ.get("EXPENSE_WORKSPACE") or ROOT)
INBOX = WORKSPACE / "inbox"            # one JSON file per submitted claim
OUTBOX = WORKSPACE / "outbox"          # one decision JSON + one reply .md per reviewed claim
STATE = WORKSPACE / "state"            # app bookkeeping (not business output)
SESSIONS_FILE = STATE / "sessions.json"    # claim id -> SDK session id (for resume)
AUDIT_FILE = STATE / "audit.jsonl"         # one line per tool call the agent made
EVAL_DIR = STATE / "evaluations"           # last policy-engine verdict per claim

# ---- model and limits -------------------------------------------------------
MODEL = os.environ.get("EXPENSE_MODEL") or "claude-sonnet-5-5"
MAX_TURNS = int(os.environ.get("EXPENSE_MAX_TURNS") or 25)             # per review / follow-up
MAX_BUDGET_USD = float(os.environ.get("EXPENSE_MAX_BUDGET_USD") or 0.75)

# ---- policy constants (EX-200 .. EX-206) -----------------------------------
DECISIONS = ["approve", "reject", "needs_info", "escalate"]
ESCALATION_TARGETS = ["manager", "finance-controller", "compliance"]
FLAGS = ["alcohol_excluded", "over_limit", "duplicate", "late_submission", "split_purchase",
         "missing_receipt", "invalid_preapproval", "prohibited_item", "double_claim",
         "monthly_cap_exceeded", "injection_attempt"]
POLICY_ARTICLES = ["EX-200", "EX-201", "EX-202", "EX-203", "EX-204", "EX-205", "EX-206"]


def ensure_dirs() -> None:
    for d in (INBOX, OUTBOX, STATE, EVAL_DIR):
        d.mkdir(parents=True, exist_ok=True)
