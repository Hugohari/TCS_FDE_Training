"""Command-line front end.

    python -m expense_review submit            enter a claim, review it, then chat about it
    python -m expense_review seed              copy the ten sample claims into inbox/
    python -m expense_review review CLM-3001   review one claim, then chat about it
    python -m expense_review chat CLM-3001     follow-up questions (resumes the saved session)
    python -m expense_review batch             review every pending claim, print a summary with cost
    python -m expense_review list | show CLM-3001
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from . import config, store


def out(text: str = "") -> None:
    print(text, flush=True)


# ------------------------------------------------------------------- display

def show_decision(claim_id: str) -> None:
    d = store.load_decision(claim_id)
    if d is None:
        out(f"  No decision saved for {claim_id} yet.")
        return
    out(f"\n  Decision for {claim_id} (revision {d.get('revision', 1)})")
    out(f"    decision          : {d['decision']}")
    out(f"    approved amount   : {d['approved_amount_usd']:.2f} USD")
    reason = f" - {d['escalate_reason']}" if d.get("escalate_reason") else ""
    out(f"    escalate to       : {d['escalate_to']}{reason}")
    out(f"    policy refs       : {', '.join(d['policy_refs'])}")
    out(f"    flags             : {', '.join(d['flags']) or 'none'}")
    out("    draft reply to the employee:")
    for line in d["reply_to_employee"].splitlines():
        out(f"      | {line}")
    out(f"    file              : outbox/{claim_id}.json")


def list_claims() -> None:
    rows = store.list_claims()
    if not rows:
        out("The inbox is empty. Use `submit`, or `seed` to load the ten sample claims.")
    for c in rows:
        d = store.load_decision(c["id"])
        verdict = f"{d['decision']} {d['approved_amount_usd']:.2f}" if d else "-"
        out(f"  {c['id']}  {c['employee']:<15} {c['vendor']:<28} {c['amount']:>9.2f} {c['currency']}  "
            f"[{c['status']}]  {verdict}")


# -------------------------------------------------------------------- agent runs

async def review_one(claim_id: str, chat_after: bool) -> dict:
    from .agent import ReviewSession, review_prompt     # imported late: needs the SDK installed
    out(f"\nReviewing {claim_id} with {config.MODEL} (max {config.MAX_TURNS} turns, "
        f"max ${config.MAX_BUDGET_USD:.2f})...")
    async with ReviewSession(claim_id) as s:
        result = await s.ask(review_prompt(claim_id))
        out(f"\n  agent summary: {result['text']}")
        if result["subtype"] != "success":
            out(f"  ! run ended with '{result['subtype']}' (limit reached or error): check the decision file")
        show_decision(claim_id)
        out(f"\n  tool calls: {len(result['tools'])}  turns: {result['turns']}  cost: ${result['cost_usd']:.4f}")
        if chat_after:
            await chat_loop(s)
        return result


async def chat_loop(session) -> None:
    out(f"\nFollow-up questions about {session.claim_id} (empty line or 'quit' to leave).")
    while True:
        try:
            line = (await asyncio.to_thread(input, "\nyou> ")).strip()
        except EOFError:
            return
        if not line or line.lower() in ("quit", "exit", "q"):
            return
        before = (store.load_decision(session.claim_id) or {}).get("revision")
        result = await session.ask(line)
        out(f"\nagent> {result['text']}")
        after = (store.load_decision(session.claim_id) or {}).get("revision")
        if after != before:
            out("  (the saved decision was updated)")
            show_decision(session.claim_id)
        out(f"  [cost ${result['cost_usd']:.4f}]")


async def chat_existing(claim_id: str) -> None:
    from .agent import ReviewSession
    if store.load_claim(claim_id) is None:
        out(f"No claim {claim_id!r} in the inbox.")
        return
    sid = store.get_session(claim_id)
    if sid is None:
        out(f"{claim_id} has no saved session yet. Run: python -m expense_review review {claim_id}")
        return
    out(f"Resuming the saved session for {claim_id} ({sid[:8]}...).")
    async with ReviewSession(claim_id, resume=sid) as s:
        show_decision(claim_id)
        await chat_loop(s)


async def batch(ids: list[str] | None, redo: bool) -> None:
    pending = [c["id"] for c in store.list_claims("all" if redo else "pending")]
    if ids:
        pending = [i for i in pending if i in ids]
    if not pending:
        out("Nothing to review.")
        return
    rows, total = [], 0.0
    for cid in pending:
        try:
            r = await review_one(cid, chat_after=False)
        except Exception as exc:                         # one bad claim must not stop the batch
            out(f"  ! {cid} failed: {exc}")
            rows.append((cid, "ERROR", 0.0, "-", 0, 0.0))
            continue
        d = store.load_decision(cid) or {}
        rows.append((cid, d.get("decision", "(none)"), d.get("approved_amount_usd", 0.0),
                     d.get("escalate_to", "-"), len(r["tools"]), r["cost_usd"]))
        total += r["cost_usd"]
    out("\n  claim      decision    amount   escalate_to         tools   cost")
    for cid, dec, amt, esc, n, cost in rows:
        out(f"  {cid:<10} {dec:<11} {amt:>7.2f}  {esc:<18} {n:>5}  ${cost:.4f}")
    out(f"\n  total cost ${total:.4f}  (average ${total / len(rows):.4f} per claim)")


# ---------------------------------------------------------------------- submit

def ask_field(label: str, default: str = "", required: bool = True) -> str:
    while True:
        shown = f" [{default}]" if default else ""
        value = input(f"  {label}{shown}: ").strip() or default
        if value or not required:
            return value
        out("    (required)")


def collect_claim_interactively() -> dict:
    out("Enter the claim (employee name exactly as in the directory).")
    return {
        "employee": ask_field("Employee full name"),
        "expense_date": ask_field("Expense date (YYYY-MM-DD)"),
        "category": ask_field(f"Category ({'/'.join(store.CATEGORIES)})"),
        "vendor": ask_field("Vendor"),
        "amount": ask_field("Amount"),
        "currency": ask_field("Currency", "USD"),
        "receipt": ask_field("Receipt (attached/missing)", "attached"),
        "pre_approval": ask_field("Pre-approval number (optional)", required=False),
        "description": ask_field("Description"),
    }


def submit(args: argparse.Namespace) -> None:
    if args.employee:      # non-interactive: everything given as flags
        data = {"employee": args.employee, "expense_date": args.date, "category": args.category,
                "vendor": args.vendor, "amount": args.amount, "currency": args.currency,
                "receipt": args.receipt, "pre_approval": args.pre_approval,
                "description": args.description}
    else:
        data = collect_claim_interactively()
    try:
        path = store.save_claim(data)
    except (ValueError, FileExistsError) as exc:
        out(f"Claim not saved: {exc}")
        sys.exit(2)
    out(f"\nSaved {path.name} -> {path}")
    if not args.no_review:
        asyncio.run(review_one(path.stem, chat_after=not args.no_chat))


# ------------------------------------------------------------------------ main

def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(prog="expense_review", description="Expense claim review assistant")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("submit", help="enter a claim (prompts, or pass --employee ... flags)")
    s.add_argument("--employee"); s.add_argument("--date"); s.add_argument("--category")
    s.add_argument("--vendor"); s.add_argument("--amount"); s.add_argument("--currency", default="USD")
    s.add_argument("--receipt", default="attached"); s.add_argument("--pre-approval", dest="pre_approval")
    s.add_argument("--description")
    s.add_argument("--no-review", action="store_true", help="only save the file")
    s.add_argument("--no-chat", action="store_true", help="review but skip follow-up questions")

    sub.add_parser("seed", help="copy data/claims.json into inbox/")
    r = sub.add_parser("review", help="review one claim"); r.add_argument("claim_id")
    r.add_argument("--no-chat", action="store_true")
    c = sub.add_parser("chat", help="follow-up questions on a reviewed claim"); c.add_argument("claim_id")
    b = sub.add_parser("batch", help="review all pending claims")
    b.add_argument("ids", nargs="*"); b.add_argument("--redo", action="store_true", help="also re-review reviewed claims")
    sub.add_parser("list", help="list claims in the inbox")
    sh = sub.add_parser("show", help="show a saved decision"); sh.add_argument("claim_id")
    a = p.parse_args(argv)

    if a.cmd == "submit":
        submit(a)
    elif a.cmd == "seed":
        added = store.seed_samples()
        out(f"Added {len(added)} sample claim(s): {', '.join(added) or 'none (already there)'}")
    elif a.cmd == "review":
        if store.load_claim(a.claim_id) is None:
            out(f"No claim {a.claim_id!r} in the inbox. Try `list`.")
            sys.exit(2)
        asyncio.run(review_one(a.claim_id, chat_after=not a.no_chat))
    elif a.cmd == "chat":
        asyncio.run(chat_existing(a.claim_id))
    elif a.cmd == "batch":
        asyncio.run(batch(a.ids, a.redo))
    elif a.cmd == "list":
        list_claims()
    elif a.cmd == "show":
        show_decision(a.claim_id)
