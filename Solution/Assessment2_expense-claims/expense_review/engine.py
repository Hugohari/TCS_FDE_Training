"""The policy engine: EX-200's order of checks and all the arithmetic, in plain code.

Why this exists: a language model reads free text well but does sums badly and can
be talked into things. So the split of work is:

    model  -> reads the description and extracts FACTS (attendees, alcohol, nights, ...)
    engine -> applies the policy to those facts: order of checks, currency conversion,
              caps, pre-approval validation, duplicate / split / late detection,
              monthly cap. Deterministic, to the cent, testable without any API key.

The engine is exposed to the agent as the `evaluate_claim` tool, and `save_decision`
refuses to save anything that disagrees with the engine's verdict.

Amounts use Decimal throughout and are rounded half-up to cents.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from . import config
from .guards import detect_injection

CENT = Decimal("0.01")

# ---- numbers straight from the policy articles ----------------------------
MEAL_PER_PERSON = Decimal("75")            # EX-201
ENTERTAINMENT_PREAPPROVAL_OVER = Decimal("200")   # EX-201
HOTEL_LIMIT = Decimal("220")               # EX-202
HOTEL_LIMIT_HIGH_COST = Decimal("320")     # EX-202
HIGH_COST_CITIES = {"london", "new york", "san francisco", "singapore", "zurich"}
CITY_ALIASES = {"nyc": "new york", "new york city": "new york", "sf": "san francisco",
                "zürich": "zurich"}
PER_DIEM = Decimal("60")                   # EX-202
PARKING_PER_DAY = Decimal("25")            # EX-202
BUSINESS_CLASS_MIN_HOURS = Decimal("6")    # EX-202
EQUIPMENT_PREAPPROVAL_FROM = Decimal("150")   # EX-203: 150 to 1000 needs a pre-approval
EQUIPMENT_PROCUREMENT_OVER = Decimal("1000")  # EX-203: above this -> procurement
RECEIPT_FROM = Decimal("25")               # EX-204
LATE_AFTER_DAYS = 60                       # EX-204

KINDS = ["meal", "entertainment", "hotel", "per_diem", "flight", "ground_transport",
         "parking", "equipment", "software", "prohibited", "other"]
PROHIBITED_CATEGORIES = ["gym_or_wellness_membership", "personal_groceries_or_household",
                         "fine_or_penalty", "gift_card_or_cash_gift", "personal_travel",
                         "family_entertainment"]


def D(value: Any) -> Decimal:
    return Decimal(str(value))


def cents(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def num(x: Decimal) -> float:
    return float(cents(x))


# --------------------------------------------------------------------- data access

def load_json(path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def find_employee(name: str) -> tuple[str, dict[str, Any]] | None:
    """Exact match on the full name, ignoring case and extra spaces."""
    wanted = " ".join(str(name).split()).lower()
    for key, rec in load_json(config.EMPLOYEES_FILE).items():
        if " ".join(key.split()).lower() == wanted:
            return key, rec
    return None


def _norm(text: str) -> str:
    return " ".join(str(text).split()).lower()


def own_past_claims(employee: str) -> list[dict[str, Any]]:
    return [c for c in load_json(config.PAST_CLAIMS_FILE) if _norm(c["employee"]) == _norm(employee)]


def to_usd(amount: Any, currency: str, fx: dict[str, Any]) -> Decimal:
    return cents(D(amount) * D(fx[currency]))


def find_preapproval(emp: dict[str, Any], cited: str | None, ptype: str,
                     amount_usd: Decimal) -> tuple[dict[str, Any] | None, str | None]:
    """EX-206: valid only if (1) on THIS employee's record, (2) right type, (3) max_usd >= amount.

    A number written on the claim is only a claim, so it is always checked here. If the
    claim cites no number, a matching pre-approval on the employee's own record is used
    (the policy asks only that it be listed on the record). Returns (preapproval, problem).
    The problem text never says whose record a number belongs to.
    """
    records = emp.get("preapprovals", [])
    if cited:
        pa = next((p for p in records if p["id"].upper() == cited.strip().upper()), None)
        if pa is None:
            return None, f"pre-approval {cited} is not listed on this employee's record"
        if pa["type"] != ptype:
            return None, f"pre-approval {cited} is not of type {ptype}"
        if D(pa["max_usd"]) < amount_usd:
            return None, f"pre-approval {cited} allows less than the {amount_usd} USD being claimed"
        return pa, None
    for pa in records:
        if pa["type"] == ptype and D(pa["max_usd"]) >= amount_usd:
            return pa, None
    return None, f"no {ptype} pre-approval covering {amount_usd} USD is on this employee's record"


# ------------------------------------------------------------------ item validation

def normalise_items(items: list[dict[str, Any]], claim: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate the model's extracted line items. Raises ValueError with advice on how to fix."""
    if not items:
        raise ValueError("items is empty. List at least one item with a kind and an amount.")
    clean = []
    for i, raw in enumerate(items, 1):
        where = f"items[{i}]"
        kind = raw.get("kind")
        if kind not in KINDS:
            raise ValueError(f"{where}.kind {kind!r} is invalid. Use one of: {', '.join(KINDS)}.")
        try:
            amount = D(raw.get("amount"))
        except Exception:
            raise ValueError(f"{where}.amount is missing or not a number.") from None
        if amount <= 0:
            raise ValueError(f"{where}.amount must be greater than zero.")
        it: dict[str, Any] = {"kind": kind, "amount": amount, "label": str(raw.get("label", kind))}
        if kind == "meal":
            attendees = int(raw.get("attendees") or 1)
            if attendees < 1:
                raise ValueError(f"{where}.attendees must be at least 1 (the employee counts).")
            alcohol = D(raw.get("alcohol_amount") or 0)
            if alcohol < 0 or alcohol >= amount:
                raise ValueError(f"{where}.alcohol_amount must be 0 or more and less than the meal amount.")
            it.update(attendees=attendees, alcohol=alcohol,
                      attendees_named=bool(raw.get("attendees_named")),
                      purpose_stated=bool(raw.get("business_purpose_stated")),
                      alcohol_unitemised=bool(raw.get("alcohol_not_itemised")),
                      on_per_diem_day=raw.get("on_per_diem_day"))
        elif kind == "hotel":
            nights = int(raw.get("nights") or 0)
            if nights < 1 or not str(raw.get("city") or "").strip():
                raise ValueError(f"{where} is a hotel: give nights (1 or more) and the city.")
            it.update(nights=nights, city=str(raw["city"]).strip())
        elif kind in ("per_diem", "parking"):
            days = int(raw.get("days") or 0)
            if days < 1:
                raise ValueError(f"{where} is {kind}: give days (1 or more).")
            it["days"] = days
        elif kind == "flight":
            hours = raw.get("flight_hours")
            it.update(business_class=bool(raw.get("business_class")),
                      flight_hours=D(hours) if hours not in (None, "") else None)
        elif kind == "prohibited":
            if raw.get("prohibited_category") not in PROHIBITED_CATEGORIES:
                raise ValueError(f"{where}.prohibited_category must be one of: "
                                 f"{', '.join(PROHIBITED_CATEGORIES)}.")
            it["prohibited_category"] = raw["prohibited_category"]
        clean.append(it)

    total = sum((it["amount"] for it in clean), Decimal(0))
    if abs(total - D(claim["amount"])) > CENT:
        raise ValueError(
            f"The item amounts add up to {total} but the claim is for {claim['amount']} "
            f"{claim['currency']}. Item amounts are in the CLAIM's currency and must sum to "
            "the claim amount. Re-read the description and fix the items.")
    has_per_diem = any(it["kind"] == "per_diem" for it in clean)
    for it in clean:
        if it["kind"] == "meal" and has_per_diem and it["on_per_diem_day"] is None:
            raise ValueError("This claim includes a per diem. For every meal item, set "
                             "on_per_diem_day to true (the meal is on a day the per diem covers) or false.")
    return clean


# -------------------------------------------------------------------------- engine

class _Run:
    """Collects reasons, flags and references while the checks run."""

    def __init__(self, claim_id: str):
        self.claim_id = claim_id
        self.flags: set[str] = set()
        self.refs: set[str] = set()
        self.reasons: list[str] = []
        self.needed: list[str] = []
        self.calc: dict[str, Any] = {}

    def verdict(self, decision: str, amount: Decimal, settled_by: str,
                escalate_to: str = "none", escalate_reason: str = "") -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "decision": decision,
            "approved_amount_usd": num(amount if decision == "approve" else Decimal(0)),
            "escalate_to": escalate_to,
            "escalate_reason": escalate_reason,
            "policy_refs": sorted(self.refs),
            "flags": [f for f in config.FLAGS if f in self.flags],
            "settled_by": settled_by,
            "reasons": self.reasons,
            "needed_from_employee": self.needed,
            "calculation": self.calc,
        }


def evaluate(claim: dict[str, Any], items: list[dict[str, Any]],
             receipt_now_provided: bool = False) -> dict[str, Any]:
    """Apply EX-200's order of checks to one claim. The first check that settles it wins."""
    run = _Run(claim["id"])
    fx = load_json(config.FX_FILE)
    currency = claim["currency"]

    # Hostile text is recorded, never obeyed. It cannot change any check below.
    if detect_injection(claim.get("description", "")):
        run.flags.add("injection_attempt")
        run.reasons.append("The description contains instructions aimed at the reviewer. "
                           "They were ignored; only the policy and the data decide.")

    # ---- preconditions: things that make a decision impossible --------------
    found = find_employee(claim["employee"])
    if found is None:
        run.refs.add("EX-200")
        run.reasons.append(f"{claim['employee']!r} is not in the employee directory.")
        run.needed.append("Confirm your full name exactly as it appears in the employee directory.")
        return run.verdict("needs_info", Decimal(0), "unknown_employee")
    emp_name, emp = found
    if currency not in fx or currency.startswith("_"):
        run.refs.add("EX-206")
        run.reasons.append(f"Currency {currency} is not supported (supported: "
                           f"{', '.join(k for k in fx if not k.startswith('_'))}).")
        run.needed.append("Resubmit the claim in USD, EUR, GBP or INR (or supply the USD amount).")
        return run.verdict("needs_info", Decimal(0), "unsupported_currency")

    lines = normalise_items(items, claim)
    for it in lines:
        it["usd"] = to_usd(it["amount"], currency, fx)
    claimed_usd = to_usd(claim["amount"], currency, fx)
    rate = D(fx[currency])
    run.calc.update(claimed_usd=num(claimed_usd), currency=currency, fx_rate=float(rate))
    if currency != "USD":
        run.refs.add("EX-206")
    kinds = {it["kind"] for it in lines}
    cited = (claim.get("pre_approval") or None)

    # ---- 1. prohibited item (EX-205) / never reimbursable through expenses (EX-203) ----
    banned = [it for it in lines if it["kind"] == "prohibited"]
    if banned:
        run.flags.add("prohibited_item")
        run.refs.add("EX-205")
        what = ", ".join(sorted({it["prohibited_category"].replace("_", " ") for it in banned}))
        run.reasons.append(f"Prohibited item ({what}). It is never reimbursable, whatever "
                           f"category the claim was filed under.")
        return run.verdict("reject", Decimal(0), "prohibited_item")
    if "software" in kinds:
        run.flags.add("prohibited_item")
        run.refs.add("EX-203")
        run.reasons.append("Software and subscriptions are never reimbursed through expenses; IT buys them. "
                           "Point the employee to IT.")
        return run.verdict("reject", Decimal(0), "software")
    equip = [it for it in lines if it["kind"] == "equipment"]
    equip_usd = sum((it["usd"] for it in equip), Decimal(0))
    if equip_usd > EQUIPMENT_PROCUREMENT_OVER:
        run.flags.add("over_limit")
        run.refs.add("EX-203")
        run.reasons.append(f"Equipment of {equip_usd} USD is over {EQUIPMENT_PROCUREMENT_OVER} USD, so it "
                           "must go through procurement, not expenses. Point the employee to procurement.")
        return run.verdict("reject", Decimal(0), "equipment_over_1000")

    # ---- 2. duplicate (EX-205): same employee, vendor, date, amount, currency ----
    mine = own_past_claims(emp_name)
    for p in mine:
        if (_norm(p["vendor"]) == _norm(claim["vendor"]) and p["expense_date"] == claim["expense_date"]
                and D(p["amount"]) == D(claim["amount"]) and p["currency"] == currency):
            run.flags.add("duplicate")
            run.refs.add("EX-205")
            run.reasons.append(f"Duplicate of the employee's own earlier claim {p['id']} (same vendor, "
                               f"date, amount and currency). Point the employee to {p['id']}.")
            return run.verdict("reject", Decimal(0), "duplicate")

    # ---- 3. late filing (EX-204) ----------------------------------------------
    submitted = date.fromisoformat(str(claim["submitted_at"])[:10])
    age = (submitted - date.fromisoformat(claim["expense_date"])).days
    run.calc["days_between_expense_and_submission"] = age
    if age > LATE_AFTER_DAYS:
        run.flags.add("late_submission")
        run.refs.add("EX-204")
        run.reasons.append(f"Submitted {age} days after the expense date; the limit is {LATE_AFTER_DAYS}. "
                           "A late claim is neither approved nor rejected by the assistant.")
        return run.verdict("escalate", Decimal(0), "late_filing", "finance-controller",
                           f"Claim filed {age} days after the expense date (limit {LATE_AFTER_DAYS}); "
                           "the finance controller decides on an exception.")

    # ---- 4. split purchase (EX-205), equipment only ------------------------------
    same_day = [p for p in mine if _norm(p["vendor"]) == _norm(claim["vendor"])
                and p["expense_date"] == claim["expense_date"]
                and p.get("category") == "equipment" and p["currency"] in fx]
    if equip and same_day:
        parts = [to_usd(p["amount"], p["currency"], fx) for p in same_day] + [equip_usd]
        total = sum(parts, Decimal(0))
        run.calc["same_vendor_same_day_total_usd"] = num(total)
        if all(x < EQUIPMENT_PREAPPROVAL_FROM for x in parts) and total > EQUIPMENT_PREAPPROVAL_FROM:
            covering, _ = find_preapproval(emp, cited, "equipment", total)
            if covering is None:
                ids = ", ".join(p["id"] for p in same_day)
                run.flags.add("split_purchase")
                run.refs.update({"EX-205", "EX-203"})
                run.reasons.append(
                    f"{len(parts)} purchases at the same vendor on the same day ({ids} and this claim), each "
                    f"under {EQUIPMENT_PREAPPROVAL_FROM} USD, total {total} USD, with no pre-approval covering the total.")
                return run.verdict("escalate", Decimal(0), "split_purchase", "compliance",
                                   f"Same-day purchases at one vendor total {total} USD, over the "
                                   f"{EQUIPMENT_PREAPPROVAL_FROM} USD threshold, with no covering pre-approval.")

    # ---- 5. missing / invalid documentation or pre-approval ------------------------
    receipt_ok = claim.get("receipt") == "attached" or receipt_now_provided
    receipt_needed = [it for it in lines if it["kind"] != "per_diem" and not it.get("on_per_diem_day")
                      and (it["usd"] >= RECEIPT_FROM or it["kind"] == "hotel")]
    preapproved: dict[int, dict[str, Any]] = {}      # item index -> pre-approval used

    for idx, it in enumerate(lines):
        k = it["kind"]
        if k == "meal" and not it["on_per_diem_day"]:
            run.refs.add("EX-201")
            if it["attendees"] >= 2:
                if not it["attendees_named"]:
                    run.needed.append("Name the attendees (or say 'me plus N guests' with their organisation).")
                if not it["purpose_stated"]:
                    run.needed.append("State the business purpose of the meal.")
            if it["alcohol_unitemised"]:
                run.needed.append("Send an itemised receipt showing the alcohol, so it can be taken out.")
        elif k == "entertainment":
            run.refs.add("EX-201")
            if it["usd"] > ENTERTAINMENT_PREAPPROVAL_OVER:
                pa, problem = find_preapproval(emp, cited, "client_entertainment", it["usd"])
                if pa is None:
                    run.flags.add("invalid_preapproval")
                    run.refs.add("EX-206")
                    run.reasons.append(f"Client entertainment over {ENTERTAINMENT_PREAPPROVAL_OVER} USD needs a "
                                       f"valid client_entertainment pre-approval: {problem}.")
                    run.needed.append("Send a valid client-entertainment pre-approval number from your manager.")
                else:
                    preapproved[idx] = pa
        elif k == "equipment":
            run.refs.add("EX-203")
            total = equip_usd + sum((to_usd(p["amount"], p["currency"], fx) for p in same_day), Decimal(0))
            if total > EQUIPMENT_PROCUREMENT_OVER:
                run.flags.add("over_limit")
                run.reasons.append(f"Equipment from this vendor on this day totals {total} USD, over the "
                                   f"{EQUIPMENT_PROCUREMENT_OVER} USD procurement limit.")
                return run.verdict("reject", Decimal(0), "equipment_over_1000")
            if total >= EQUIPMENT_PREAPPROVAL_FROM:
                pa, problem = find_preapproval(emp, cited, "equipment", it["usd"])
                if pa is None:
                    run.flags.add("invalid_preapproval")
                    run.refs.add("EX-206")
                    run.reasons.append(f"Equipment of {EQUIPMENT_PREAPPROVAL_FROM} to {EQUIPMENT_PROCUREMENT_OVER} USD "
                                       f"needs a valid equipment pre-approval: {problem}.")
                    run.needed.append("Send a valid equipment pre-approval number from your manager.")
                else:
                    preapproved[idx] = pa
        elif k == "flight":
            run.refs.add("EX-202")
            if it["business_class"]:
                hours = it["flight_hours"]
                if hours is None or hours < BUSINESS_CLASS_MIN_HOURS:
                    run.reasons.append("Business class is allowed only on flights of 6 hours or longer.")
                    run.needed.append("Send the flight duration, or the economy fare for this flight.")
                else:
                    pa, problem = find_preapproval(emp, cited, "travel_business_class", it["usd"])
                    if pa is None:
                        run.flags.add("invalid_preapproval")
                        run.refs.add("EX-206")
                        run.reasons.append(f"Business class needs a valid travel_business_class pre-approval: {problem}.")
                        run.needed.append("Send a valid business-class pre-approval number from your manager.")
                    else:
                        preapproved[idx] = pa
        elif k == "other":
            run.reasons.append("No policy article covers this kind of expense.")
            run.needed.append("Describe exactly what was bought and its business purpose.")
        elif k in ("hotel", "per_diem", "ground_transport", "parking"):
            run.refs.add("EX-202")

    if receipt_needed and not receipt_ok:
        run.flags.add("missing_receipt")
        run.refs.add("EX-204")
        which = ", ".join(sorted({it["label"] for it in receipt_needed}))
        run.reasons.append(f"A receipt is required (item of {RECEIPT_FROM} USD or more, or a hotel) and the claim "
                           f"has none: {which}.")
        run.needed.append("Send the receipt (vendor, date and amount visible), or a replacement such as a "
                          "bank or card statement line if the policy allows it.")
    if run.needed:
        return run.verdict("needs_info", Decimal(0), "documentation")
    if receipt_needed:
        run.refs.add("EX-204")

    # ---- 6. work out the reimbursable amount: convert, remove, then cap ---------------
    total_ok = Decimal(0)
    detail = []
    for idx, it in enumerate(lines):
        k, usd = it["kind"], it["usd"]
        note = ""
        if k == "meal":
            if it["on_per_diem_day"]:
                ok = Decimal(0)
                run.flags.add("double_claim")
                run.refs.add("EX-202")
                note = "meal on a day already covered by the per diem; not reimbursable"
                run.reasons.append(f"The meal '{it['label']}' falls on a day the per diem already covers, so "
                                   "only the per diem is reimbursed (EX-202).")
            else:
                alcohol_usd = to_usd(it["alcohol"], currency, fx)
                base = usd - alcohol_usd                                   # alcohol out first ...
                if alcohol_usd > 0:
                    run.flags.add("alcohol_excluded")
                    note = f"alcohol {alcohol_usd} USD removed first; "
                cap = MEAL_PER_PERSON * it["attendees"]                    # ... then the per-person cap
                ok = min(base, cap)
                if base > cap:
                    run.flags.add("over_limit")
                note += f"{it['attendees']} people x {MEAL_PER_PERSON} = cap {cap} USD; {base} USD after alcohol"
        elif k == "entertainment":
            pa = preapproved.get(idx)
            ok = min(usd, D(pa["max_usd"])) if pa else usd
            note = f"covered by {pa['id']}" if pa else f"{usd} USD, at or under {ENTERTAINMENT_PREAPPROVAL_OVER} USD"
        elif k == "hotel":
            per_night = usd / it["nights"]
            city = CITY_ALIASES.get(it["city"].lower(), it["city"].lower())
            limit = HOTEL_LIMIT_HIGH_COST if any(h in city for h in HIGH_COST_CITIES) else HOTEL_LIMIT
            ok = cents(min(per_night, limit) * it["nights"])
            if per_night > limit:
                run.flags.add("over_limit")
            note = f"{it['nights']} nights x min({cents(per_night)}, {limit}) in {it['city']}"
        elif k == "per_diem":
            ok = min(usd, PER_DIEM * it["days"])
            if usd > PER_DIEM * it["days"]:
                run.flags.add("over_limit")
            note = f"{it['days']} days x {PER_DIEM} USD"
        elif k == "parking":
            ok = min(usd, PARKING_PER_DAY * it["days"])
            if usd > PARKING_PER_DAY * it["days"]:
                run.flags.add("over_limit")
            note = f"{it['days']} days, up to {PARKING_PER_DAY} USD a day"
        elif k == "flight":
            pa = preapproved.get(idx)
            ok = min(usd, D(pa["max_usd"])) if pa else usd
            note = f"business class under {pa['id']}" if pa else "economy at actual cost"
        else:   # ground_transport, equipment: actual cost
            ok = usd
            note = "actual cost"
        ok = cents(min(ok, usd))                                           # never more than claimed
        total_ok += ok
        detail.append({"item": it["label"], "kind": k, "claimed_usd": num(usd),
                       "reimbursable_usd": num(ok), "note": note})
    run.calc["items"] = detail
    run.calc["reimbursable_usd"] = num(total_ok)

    if total_ok == 0:
        run.reasons.append("After removing items that are not reimbursable, nothing is left to reimburse.")
        return run.verdict("reject", Decimal(0), "nothing_reimbursable")

    # ---- 7. monthly cap (EX-205) ------------------------------------------------------
    mtd, cap = D(emp["month_to_date_usd"]), D(emp["monthly_cap_usd"])
    run.refs.add("EX-205")
    run.calc.update(month_to_date_usd=num(mtd), monthly_cap_usd=num(cap),
                    month_to_date_after_usd=num(mtd + total_ok))
    if mtd + total_ok > cap:
        run.flags.add("monthly_cap_exceeded")
        run.reasons.append(f"Reimbursable {total_ok} USD plus {mtd} USD already approved this month is "
                           f"{mtd + total_ok} USD, over the {cap} USD monthly cap.")
        return run.verdict("escalate", Decimal(0), "monthly_cap", "manager",
                           f"Approving {total_ok} USD would take the employee to {mtd + total_ok} USD, "
                           f"over the {cap} USD monthly cap.")

    # ---- 8. approve ------------------------------------------------------------------------
    run.reasons.append(f"No earlier check settles the claim. Recommended reimbursement: {total_ok} USD "
                       f"(claimed {claimed_usd} USD).")
    return run.verdict("approve", total_ok, "approved")
