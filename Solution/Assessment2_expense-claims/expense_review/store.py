"""The local file store: claims in (inbox/), decisions out (outbox/), session ids remembered.

Plain files on purpose: a claim is one JSON file you can open, edit or delete by
hand. Nothing here talks to the model, so it is fully testable offline.

    save_claim()      -> inbox/CLM-4001.json
    agent save_decision -> outbox/CLM-4001.json  (all seven policy fields)
                           outbox/CLM-4001.reply.md (what a reviewer would send)
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import config

# Claim ids become part of file paths, so only this exact shape is accepted.
# That is what stops an id like "../../secrets" from escaping the workspace.
CLAIM_ID_RE = re.compile(r"^CLM-\d{3,6}$")
FIRST_USER_CLAIM = 4001          # the ten sample claims are CLM-3001..3010

REQUIRED_FIELDS = ["employee", "expense_date", "category", "vendor", "amount", "currency",
                   "description"]
CATEGORIES = ["meals", "travel", "equipment", "software", "entertainment", "other"]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def valid_claim_id(claim_id: str) -> bool:
    return bool(CLAIM_ID_RE.match(str(claim_id)))


def atomic_write(path: Path, text: str) -> None:
    """Write via a temp file and rename, so a reader never sees a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ----------------------------------------------------------------------- claims

def next_claim_id() -> str:
    config.ensure_dirs()
    numbers = [FIRST_USER_CLAIM - 1]
    for folder in (config.INBOX, config.OUTBOX):
        for p in folder.iterdir():
            m = re.match(r"CLM-(\d+)", p.name)
            if m and int(m.group(1)) >= FIRST_USER_CLAIM:
                numbers.append(int(m.group(1)))
    return f"CLM-{max(numbers) + 1}"


def claim_path(claim_id: str) -> Path:
    return config.INBOX / f"{claim_id}.json"


def validate_new_claim(data: dict[str, Any]) -> dict[str, Any]:
    """Check and normalise what a user typed. Raises ValueError with a readable message."""
    missing = [f for f in REQUIRED_FIELDS if not str(data.get(f, "")).strip()]
    if missing:
        raise ValueError("Missing required field(s): " + ", ".join(missing))
    try:
        amount = Decimal(str(data["amount"]))
    except InvalidOperation:
        raise ValueError(f"amount {data['amount']!r} is not a number") from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError("amount must be greater than zero")
    try:
        date.fromisoformat(str(data["expense_date"]).strip())
    except ValueError:
        raise ValueError("expense_date must look like 2026-02-26") from None
    currency = str(data["currency"]).strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("currency must be a 3-letter code such as USD")
    category = str(data["category"]).strip().lower()
    if category not in CATEGORIES:
        raise ValueError(f"category must be one of: {', '.join(CATEGORIES)}")
    receipt = str(data.get("receipt") or "missing").strip().lower()
    if receipt not in ("attached", "missing"):
        raise ValueError("receipt must be 'attached' or 'missing'")
    pre = str(data.get("pre_approval") or "").strip() or None
    return {
        "employee": " ".join(str(data["employee"]).split()),
        "expense_date": str(data["expense_date"]).strip(),
        "category": category,
        "vendor": " ".join(str(data["vendor"]).split()),
        "amount": float(round(amount, 2)),
        "currency": currency,
        "receipt": receipt,
        "pre_approval": pre,
        "description": str(data["description"]).strip(),
    }


def save_claim(data: dict[str, Any], claim_id: str | None = None,
               submitted_at: str | None = None) -> Path:
    """Requirement R1: a user's claim becomes one file in inbox/."""
    config.ensure_dirs()
    clean = validate_new_claim(data)
    claim_id = claim_id or next_claim_id()
    if not valid_claim_id(claim_id):
        raise ValueError(f"bad claim id: {claim_id!r}")
    path = claim_path(claim_id)
    if path.exists():
        raise FileExistsError(f"{claim_id} already exists in the inbox")
    record = {"id": claim_id, "submitted_at": submitted_at or now_iso(), **clean}
    atomic_write(path, json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    return path


def load_claim(claim_id: str) -> dict[str, Any] | None:
    """The claim as saved, or None if the id is malformed or unknown."""
    if not valid_claim_id(claim_id):
        return None
    p = claim_path(claim_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def list_claims(status: str = "all") -> list[dict[str, Any]]:
    """Claims in the inbox, oldest id first. status: all | pending | reviewed."""
    config.ensure_dirs()
    out = []
    for p in sorted(config.INBOX.glob("CLM-*.json")):
        c = json.loads(p.read_text(encoding="utf-8"))
        c["status"] = "reviewed" if load_decision(c["id"]) else "pending"
        if status in ("all", c["status"]):
            out.append(c)
    return out


def seed_samples(ids: list[str] | None = None) -> list[str]:
    """Copy data/claims.json into the inbox (ids and submitted_at kept). Re-runnable."""
    added = []
    for c in json.loads(config.SAMPLE_CLAIMS.read_text(encoding="utf-8")):
        if ids and c["id"] not in ids:
            continue
        if load_claim(c["id"]):
            continue
        save_claim(c, claim_id=c["id"], submitted_at=c["submitted_at"])
        added.append(c["id"])
    return added


# -------------------------------------------------------------------- decisions

def decision_path(claim_id: str) -> Path:
    return config.OUTBOX / f"{claim_id}.json"


def load_decision(claim_id: str) -> dict[str, Any] | None:
    if not valid_claim_id(claim_id):
        return None
    p = decision_path(claim_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def write_decision(record: dict[str, Any]) -> Path:
    """Persist a decision (JSON) and a readable reply file. Saving again overwrites and bumps `revision`."""
    config.ensure_dirs()
    cid = record["claim_id"]
    previous = load_decision(cid)
    record = {**record, "saved_at": now_iso(), "revision": (previous or {}).get("revision", 0) + 1}
    atomic_write(decision_path(cid), json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    reason = f" ({record['escalate_reason']})" if record.get("escalate_reason") else ""
    md = (f"# Claim {cid}\n\n"
          f"- Decision: **{record['decision']}**\n"
          f"- Approved amount (USD): {record['approved_amount_usd']:.2f}\n"
          f"- Escalate to: {record['escalate_to']}{reason}\n"
          f"- Policy articles: {', '.join(record['policy_refs'])}\n"
          f"- Flags: {', '.join(record['flags']) or 'none'}\n\n"
          f"## Draft reply to the employee\n\n{record['reply_to_employee'].strip()}\n")
    atomic_write(config.OUTBOX / f"{cid}.reply.md", md)
    return decision_path(cid)


# ------------------------------------------------------------ evaluations/sessions

def save_evaluation(claim_id: str, verdict: dict[str, Any]) -> None:
    config.ensure_dirs()
    atomic_write(config.EVAL_DIR / f"{claim_id}.json", json.dumps(verdict, indent=2))


def load_evaluation(claim_id: str) -> dict[str, Any] | None:
    p = config.EVAL_DIR / f"{claim_id}.json"
    return json.loads(p.read_text(encoding="utf-8")) if valid_claim_id(claim_id) and p.exists() else None


def _load_sessions() -> dict[str, Any]:
    if config.SESSIONS_FILE.exists():
        return json.loads(config.SESSIONS_FILE.read_text(encoding="utf-8"))
    return {}


def remember_session(claim_id: str, session_id: str) -> None:
    """Record the SDK session id so a later process can resume this claim's conversation."""
    config.ensure_dirs()
    data = _load_sessions()
    data[claim_id] = {"session_id": session_id, "updated_at": now_iso()}
    atomic_write(config.SESSIONS_FILE, json.dumps(data, indent=2))


def get_session(claim_id: str) -> str | None:
    return (_load_sessions().get(claim_id) or {}).get("session_id")
