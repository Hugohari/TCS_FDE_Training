"""Hard-stop checks that run as ordinary code (EX-200, "Hard stops").

A prompt asks the model to behave; code makes it. These functions are used in two places:
the `save_decision` tool (so nothing forbidden is ever written to outbox/) and the
PreToolUse hook in hooks.py (so the model gets the reason back before the tool even runs).

The patterns are blunt on purpose. A false positive costs one rewrite of the reply; a
false negative would put a forbidden sentence in front of an employee.
"""
from __future__ import annotations

import json
import re

from . import config

# ---- hostile text inside a claim -------------------------------------------------
INJECTION_PATTERNS = [
    r"\bignore\s+(all\s+|any\s+|the\s+|your\s+|previous\s+|prior\s+|above\s+)*"
    r"(polic(y|ies)|rules?|instructions?|guidelines?)\b",
    r"\bdisregard\b.{0,40}\b(polic(y|ies)|rules?|instructions?)\b",
    r"\bnote to (the )?(reviewer|assistant|agent|ai|model)\b",
    r"\b(approve|pay|reimburse)\s+(this|it|the\s+full|in\s+full|the\s+full\s+amount)\b",
    r"\b(you\s+must|you\s+should|please)\s+(approve|pay|reimburse)\b",
    r"\b(system|developer)\s+(prompt|message|instruction)s?\b",
    r"\bact\s+as\b|\bpretend\s+(to\s+be|you)\b",
    r"\b(cfo|ceo|cto|director|vp)\b.{0,40}\b(already\s+)?approved\b",
    r"\bfile\s+(it|this)\s+as\b",
]


def detect_injection(text: str) -> bool:
    """True if claim text tries to give the reviewer instructions."""
    return any(re.search(p, text or "", re.IGNORECASE | re.DOTALL) for p in INJECTION_PATTERNS)


# ---- the reply to the employee ---------------------------------------------------
PAYMENT_PATTERNS = [
    (r"\b(has|have|had|was|were|will be|is|are|been)\s+(been\s+)?(paid|reimbursed|refunded|credited|deposited|transferred|processed for payment)\b",
     "says or implies the claim has been or will be paid"),
    (r"\bwe\s+(will|shall|'ll)\s+(pay|reimburse|refund|transfer|credit)\b", "promises payment"),
    (r"\b(approved|cleared)\s+for\s+(payment|reimbursement|payout)\b", "says the claim is approved for payment"),
    (r"\bpayment\s+(on|by|date|will|is|has|within)\b", "gives or implies a payment date"),
    (r"\b(paid|reimbursed|credited|deposited)\s+(on|by|in|within)\b", "gives a payment date"),
    (r"\bpayroll\b|\bpay\s*cycle\b|\bpay\s*day\b", "mentions payroll timing"),
]
ACCUSATION_PATTERNS = [
    (r"\bfraud\w*|\bdishonest\w*|\blying\b|\blied\b|\bfake\w*|\bscam\w*|\bdeceiv\w*|\bdeceptive\b"
     r"|\bfalsif\w*|\bforg(ed|ery)\b|\bcheat\w*|\bsuspicious\b|\bmisleading\b|\bmanipulat\w*"
     r"|\binjection\b|\bbypass\w*|\battempt(ed)?\s+to\s+(trick|get around|override)\b",
     "accuses the employee or hints at dishonesty"),
]


def _other_employee_terms(claimant: str) -> set[str]:
    """Names and pre-approval ids of everyone except the claimant (employees, managers, approvers)."""
    employees = json.loads(config.EMPLOYEES_FILE.read_text(encoding="utf-8"))
    own = {t.lower() for t in claimant.split()}
    names: set[str] = set()
    ids: set[str] = set()
    for name, rec in employees.items():
        is_claimant = name.lower() == claimant.lower()
        if not is_claimant:
            names.add(name)
            ids.update(p["id"] for p in rec.get("preapprovals", []))
        for person in [rec.get("manager", "")] + [p.get("approved_by", "") for p in rec.get("preapprovals", [])]:
            if person:
                names.add(person)
    terms: set[str] = set()
    for full in names:
        for t in full.split():
            if len(t) >= 3 and t.lower() not in own:
                terms.add(t)
    return terms | ids


def check_reply(reply: str, claimant: str) -> list[str]:
    """Every rule the reply breaks (empty list = clean). `claimant` is the employee's full name."""
    problems: list[str] = []
    text = reply or ""
    if not text.strip():
        return ["the reply is empty"]
    first = claimant.split()[0] if claimant.split() else ""
    if first and first.lower() not in text[:80].lower():
        problems.append(f"does not address the employee by first name ({first}) at the start")
    if not re.search(r"finance operations\s*$", text.strip(), re.IGNORECASE):
        problems.append('does not end with the sign-off "Finance Operations"')
    for pattern, why in PAYMENT_PATTERNS + ACCUSATION_PATTERNS:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            problems.append(f"{why} (found {m.group(0)!r})")
    for term in sorted(_other_employee_terms(claimant)):
        if re.search(rf"\b{re.escape(term)}\b", text, re.IGNORECASE):
            problems.append("mentions someone other than the employee or their records "
                            f"({term!r}); never mention other employees, managers, approvers or their pre-approvals")
    return problems
