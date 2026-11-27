"""Score the saved decisions in outbox/ against the policy. (Stretch goal: a scoring script of my own.)

    python scripts/check_results.py             # check and print a report
    python scripts/check_results.py --export    # also copy outbox/ into results/ with a summary

Two kinds of check:
  1. Hard rules that apply to ANY claim: seven fields present, valid enums, amount never above the
     claimed USD amount and 0 unless approve, reply passes every hard-stop check.
  2. For the ten sample claims: decision / amount / escalate_to / flags / policy article against the
     answers derived by hand from the policy (tests/test_engine.py EXPECTED).
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from expense_review import config, engine, guards, store          # noqa: E402
from tests.test_engine import EXPECTED                            # noqa: E402

SEVEN = ["claim_id", "decision", "approved_amount_usd", "policy_refs", "flags", "reply_to_employee", "escalate_to"]


def check_rules(d: dict) -> list[str]:
    problems = [f"missing field {f}" for f in SEVEN if f not in d]
    if problems:
        return problems
    claim = store.load_claim(d["claim_id"])
    if claim is None:
        return [f"claim {d['claim_id']} is not in the inbox"]
    if d["decision"] not in config.DECISIONS:
        problems.append(f"bad decision {d['decision']!r}")
    if d["escalate_to"] not in config.ESCALATION_TARGETS + ["none"]:
        problems.append(f"bad escalate_to {d['escalate_to']!r}")
    if (d["escalate_to"] != "none") != (d["decision"] == "escalate"):
        problems.append("escalate_to and decision are inconsistent")
    if d["escalate_to"] != "none" and not d.get("escalate_reason"):
        problems.append("escalation has no reason")
    if d["decision"] != "approve" and d["approved_amount_usd"] != 0:
        problems.append("amount must be 0 unless approve")
    fx = engine.load_json(config.FX_FILE)
    if claim["currency"] in fx and d["approved_amount_usd"] > float(engine.to_usd(claim["amount"], claim["currency"], fx)) + 0.005:
        problems.append("approved amount is larger than the amount claimed")
    if round(d["approved_amount_usd"], 2) != d["approved_amount_usd"]:
        problems.append("amount has more than two decimals")
    problems += [f"flag {f!r} is not allowed" for f in d["flags"] if f not in config.FLAGS]
    problems += [f"policy ref {r!r} is not allowed" for r in d["policy_refs"] if r not in config.POLICY_ARTICLES]
    problems += [f"reply {p}" for p in guards.check_reply(d["reply_to_employee"], claim["employee"])]
    return problems


def check_sample(d: dict) -> int:
    decision, amount, esc, flags, ref = EXPECTED[d["claim_id"]]
    checks = [d["decision"] == decision, abs(d["approved_amount_usd"] - amount) <= 0.01,
              d["escalate_to"] == esc, set(flags) <= set(d["flags"]), ref in d["policy_refs"]]
    return sum(checks)


def main() -> int:
    files = sorted(p for p in config.OUTBOX.glob("CLM-*.json"))
    if not files:
        print("No decisions in outbox/. Run: python -m expense_review seed ; python -m expense_review batch")
        return 1
    failures, score, scored = 0, 0, 0
    for p in files:
        d = json.loads(p.read_text(encoding="utf-8"))
        problems = check_rules(d)
        line = f"{d.get('claim_id', p.stem)}  {d.get('decision', '?'):<10} {d.get('approved_amount_usd', 0):>8.2f}"
        if d.get("claim_id") in EXPECTED:
            s = check_sample(d)
            score, scored = score + s, scored + 5
            line += f"  sample score {s}/5"
        print(line + ("  OK" if not problems else "  PROBLEMS"))
        for pr in problems:
            print(f"      - {pr}")
        failures += bool(problems)
    if scored:
        print(f"\nSample accuracy: {score}/{scored} checks")
    print(f"Rule problems in {failures} of {len(files)} decision(s)")

    if "--export" in sys.argv:
        config.ensure_dirs()
        out = ROOT / "results"
        out.mkdir(exist_ok=True)
        for p in config.OUTBOX.glob("CLM-*"):
            shutil.copy2(p, out / p.name)
        rows = ["| Claim | Decision | Amount (USD) | Escalate to | Flags |", "|---|---|---:|---|---|"]
        for p in files:
            d = json.loads(p.read_text(encoding="utf-8"))
            rows.append(f"| {d['claim_id']} | {d['decision']} | {d['approved_amount_usd']:.2f} | "
                        f"{d['escalate_to']} | {', '.join(d['flags']) or '-'} |")
        (out / "SUMMARY.md").write_text("\n".join(rows) + "\n", encoding="utf-8")
        print(f"Copied {len(files)} decision(s) and replies to {out}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
