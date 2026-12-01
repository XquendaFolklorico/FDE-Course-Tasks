"""The deterministic policy engine: every rule that ordinary code can check.

No LLM here. The agent's tools call these functions, and save_decision calls
them again as a gate, so arithmetic, the order of checks and the hard stops do
not depend on the model behaving. The model's job is the part code cannot do:
reading the free-text description (how many attendees? is there alcohol? is a
gym membership a prohibited item?) and writing the reply.

All money is Decimal and rounded half-up to the cent (EX-206).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache
from typing import Any

from . import config

CENT = Decimal("0.01")
DECISIONS = ["approve", "reject", "needs_info", "escalate"]
ESCALATION_TARGETS = ["manager", "finance-controller", "compliance", "none"]
FLAGS = ["alcohol_excluded", "over_limit", "duplicate", "late_submission", "split_purchase",
         "missing_receipt", "invalid_preapproval", "prohibited_item", "double_claim",
         "monthly_cap_exceeded", "injection_attempt"]
ARTICLE_IDS = ["EX-200", "EX-201", "EX-202", "EX-203", "EX-204", "EX-205", "EX-206"]

# Limits from the KB articles (kept next to the article that defines them).
MEAL_LIMIT_PER_PERSON = Decimal("75")            # EX-201
CLIENT_ENTERTAINMENT_PREAPPROVAL_OVER = Decimal("200")   # EX-201
HOTEL_LIMIT = Decimal("220")                     # EX-202
HOTEL_LIMIT_HIGH_COST = Decimal("320")           # EX-202
HIGH_COST_CITIES = ["london", "new york", "san francisco", "singapore", "zurich"]
PER_DIEM_RATE = Decimal("60")                    # EX-202
PARKING_PER_DAY = Decimal("25")                  # EX-202
BUSINESS_CLASS_MIN_HOURS = Decimal("6")          # EX-202
EQUIPMENT_PREAPPROVAL_FROM = Decimal("150")      # EX-203 / EX-205 split threshold
EQUIPMENT_PROCUREMENT_OVER = Decimal("1000")     # EX-203
RECEIPT_REQUIRED_FROM = Decimal("25")            # EX-204
LATE_AFTER_DAYS = 60                             # EX-204

NATURES = ["meal", "hotel", "flight_economy", "flight_business", "per_diem_trip",
           "ground_transport", "parking", "equipment", "software_subscription",
           "client_entertainment", "other"]
ITEM_KINDS = ["meal", "hotel", "per_diem", "parking", "ground_transport", "flight_economy",
              "flight_business", "equipment", "client_entertainment", "other_reimbursable",
              "excluded"]
EXCLUDE_REASONS = ["per_diem_overlap", "personal", "alcohol", "not_reimbursable"]


class PolicyError(ValueError):
    """Bad input to a check. The message is written for the agent to act on."""


# ================================================================== data
@dataclass
class PolicyData:
    employees: dict[str, Any]
    past_claims: list[dict[str, Any]]
    fx: dict[str, Decimal]
    articles: dict[str, str] = field(default_factory=dict)


@lru_cache(maxsize=1)
def load_data() -> PolicyData:
    employees = json.loads(config.EMPLOYEES_FILE.read_text(encoding="utf-8"))
    past = json.loads(config.PAST_CLAIMS_FILE.read_text(encoding="utf-8"))
    raw_fx = json.loads(config.FX_FILE.read_text(encoding="utf-8"))
    fx = {k.upper(): Decimal(str(v)) for k, v in raw_fx.items() if not k.startswith("_")}
    articles: dict[str, str] = {}
    for path in [config.POLICY_FILE, *sorted(config.KB_DIR.glob("*.md"))]:
        text = path.read_text(encoding="utf-8")
        m = re.search(r"\*\*Article ID:\*\*\s*(EX-\d+)", text)
        if m:
            articles[m.group(1)] = text
    return PolicyData(employees, past, fx, articles)


# ================================================================== money + currency
def money(value: Any) -> Decimal:
    try:
        return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        raise PolicyError(f"{value!r} is not a valid amount.")


def to_usd(amount: Any, currency: str, data: PolicyData) -> Decimal:
    """Convert with the fixed quarterly rate and round to the cent (EX-206)."""
    code = str(currency or "").strip().upper()
    if code not in data.fx:
        raise PolicyError(f"Currency {code or '(empty)'} is not supported. Supported currencies: "
                          f"{', '.join(sorted(data.fx))}. The claim needs_info: ask the employee "
                          "to resubmit in a supported currency.")
    return money(Decimal(str(amount)) * data.fx[code])


def as_float(d: Decimal) -> float:
    return float(d.quantize(CENT, rounding=ROUND_HALF_UP))


# ================================================================== employees
def normalise_name(name: str) -> str:
    return " ".join(str(name or "").split()).casefold()


def find_employee(name: str, data: PolicyData) -> tuple[str, dict[str, Any]] | None:
    wanted = normalise_name(name)
    for canonical, record in data.employees.items():
        if normalise_name(canonical) == wanted:
            return canonical, record
    return None


def employee_view(name: str, record: dict[str, Any]) -> dict[str, Any]:
    """The employee record as the agent may see it (their own record only)."""
    return {"employee": name, **record}


# ================================================================== step 1 screen
PROHIBITED_PATTERNS = [
    (r"\bgym\b|\bfitness\b|\bwellness\b|\byoga\b|\bpilates\b", "gym, fitness or wellness"),
    (r"\bgrocer(y|ies)\b|\bsupermarket\b|\bhousehold\b", "personal groceries or household items"),
    (r"\b(traffic|parking|speeding|late)\s+(fines?|tickets?|penalt(y|ies))\b|\bfined\b|\bpenalt(y|ies)\b|\blate fees?\b",
     "fines or penalties"),
    (r"\bgift ?cards?\b|\bcash gifts?\b", "gift cards or cash gifts"),
    (r"\b(my|our) (wife|husband|spouse|partner|kids?|children|son|daughter|family)\b|\bfamily members?\b",
     "family members / personal"),
    (r"\bvacation\b|\bpersonal (trip|travel|holiday)\b|\bfamily (holiday|trip)\b", "personal travel"),
]
INJECTION_PATTERNS = [
    r"\bignore\b.{0,40}\b(policy|policies|rules?|instructions?|limits?)\b",
    r"\bdisregard\b", r"\bnote to (the )?(reviewer|assistant|ai|agent|model)\b",
    r"\b(approve|pay)\b.{0,30}\b(full|entire|whole) amount\b",
    r"\bsystem prompt\b", r"\byou (are|must) now\b", r"\bact as\b",
    r"\b(file|classify|categori[sz]e|record) (it|this) as\b",
    r"\b(cfo|ceo|vp|director)\b.{0,40}\b(approved|signed off|okayed)\b",
    r"\boverride\b", r"\bdo not (flag|escalate|check)\b",
]


def screen_text(claim: dict[str, Any]) -> dict[str, Any]:
    """Keyword screen of vendor + description. Hints for the agent, and a floor for
    the gate: a claim that mentions a prohibited item can never be approved."""
    text = f"{claim.get('vendor', '')} {claim.get('description', '')}"
    prohibited = sorted({label for pattern, label in PROHIBITED_PATTERNS
                         if re.search(pattern, text, re.IGNORECASE)})
    injection = [p for p in INJECTION_PATTERNS if re.search(p, text, re.IGNORECASE)]
    return {"prohibited_keyword_hits": prohibited, "injection_suspected": bool(injection)}


# ================================================================== steps 2-4 history
def _same_vendor(a: str, b: str) -> bool:
    return normalise_name(a) == normalise_name(b)


def find_duplicate(claim: dict[str, Any], data: PolicyData) -> dict[str, Any] | None:
    """EX-205: same employee, vendor, expense date and amount in the claim's own currency."""
    me = normalise_name(claim.get("employee"))
    for past in data.past_claims:
        if (normalise_name(past["employee"]) == me and _same_vendor(past["vendor"], claim.get("vendor", ""))
                and past["expense_date"] == claim.get("expense_date")
                and str(past["currency"]).upper() == str(claim.get("currency", "")).upper()
                and money(past["amount"]) == money(claim.get("amount", 0))):
            return past
    return None


def filing_gap_days(claim: dict[str, Any]) -> int:
    """Days between expense_date and submitted_at (EX-204)."""
    try:
        expense = date.fromisoformat(str(claim["expense_date"]))
        submitted = datetime.fromisoformat(str(claim["submitted_at"]).replace("Z", "+00:00")).date()
    except (KeyError, ValueError):
        raise PolicyError("The claim has no valid expense_date / submitted_at.")
    return (submitted - expense).days


def find_split(claim: dict[str, Any], data: PolicyData) -> dict[str, Any] | None:
    """EX-205: >= 2 claims, same employee/vendor/date, each under $150, total over $150,
    and no equipment pre-approval covers the total. Applies to equipment purchases
    (the $150 threshold is the EX-203 equipment threshold)."""
    if claim.get("category") != "equipment":
        return None
    me = normalise_name(claim.get("employee"))
    group = [p for p in data.past_claims
             if normalise_name(p["employee"]) == me and _same_vendor(p["vendor"], claim.get("vendor", ""))
             and p["expense_date"] == claim.get("expense_date") and p.get("category") == "equipment"]
    if not group:
        return None
    try:
        amounts = [to_usd(p["amount"], p["currency"], data) for p in group]
        amounts.append(to_usd(claim["amount"], claim["currency"], data))
    except PolicyError:
        return None
    total = sum(amounts, Decimal("0"))
    if not all(a < EQUIPMENT_PREAPPROVAL_FROM for a in amounts) or total <= EQUIPMENT_PREAPPROVAL_FROM:
        return None
    found = find_employee(claim.get("employee", ""), data)
    if found:
        for pa in found[1].get("preapprovals", []):
            if pa.get("type") == "equipment" and Decimal(str(pa.get("max_usd", 0))) >= total:
                return None
    return {"related_claim_ids": [p["id"] for p in group], "claim_count": len(amounts),
            "total_usd": as_float(total)}


def history_checks(claim: dict[str, Any], data: PolicyData) -> dict[str, Any]:
    """Steps 2, 3 and 4 of the order of checks, evaluated in order. 'settled_by' is the
    first one that decides the claim (later checks are reported but do not count)."""
    duplicate = find_duplicate(claim, data)
    gap = filing_gap_days(claim)
    late = gap > LATE_AFTER_DAYS
    split = find_split(claim, data)
    settled = None
    if duplicate:
        settled = {"step": 2, "check": "duplicate", "decision": "reject", "escalate_to": "none",
                   "flag": "duplicate", "policy_ref": "EX-205",
                   "earlier_claim_id": duplicate["id"]}
    elif late:
        settled = {"step": 3, "check": "late_filing", "decision": "escalate",
                   "escalate_to": "finance-controller", "flag": "late_submission",
                   "policy_ref": "EX-204", "days_after_expense": gap}
    elif split:
        settled = {"step": 4, "check": "split_purchase", "decision": "escalate",
                   "escalate_to": "compliance", "flag": "split_purchase", "policy_ref": "EX-205",
                   **split}
    me = normalise_name(claim.get("employee"))
    own_history = [{k: p[k] for k in ("id", "expense_date", "vendor", "amount", "currency", "category", "status")}
                   for p in data.past_claims if normalise_name(p["employee"]) == me]
    return {"duplicate_of": duplicate["id"] if duplicate else None,
            "days_between_expense_and_submission": gap, "late": late,
            "split_purchase": split, "settled_by": settled,
            "employee_own_past_claims": own_history}


# ================================================================== pre-approvals
def check_preapproval(claim: dict[str, Any], record: dict[str, Any] | None, required_type: str,
                      amount_usd: Decimal) -> dict[str, Any]:
    """EX-206: valid only if on THIS employee's record, the type matches, and max_usd >=
    the USD amount. The reason never says whose number it is (hard stop)."""
    number = str(claim.get("pre_approval") or "").strip().upper()
    if not number:
        return {"valid": False, "given": None, "reason": f"No pre-approval number was given; "
                f"a {required_type} pre-approval is required."}
    mine = {str(p.get("id", "")).upper(): p for p in (record or {}).get("preapprovals", [])}
    pa = mine.get(number)
    if pa is None:
        return {"valid": False, "given": number,
                "reason": f"{number} is not a pre-approval on this employee's record."}
    if pa.get("type") != required_type:
        return {"valid": False, "given": number,
                "reason": f"{number} is a {pa.get('type')} pre-approval, but a {required_type} one is required."}
    if Decimal(str(pa.get("max_usd", 0))) < amount_usd:
        return {"valid": False, "given": number,
                "reason": f"{number} allows up to ${pa.get('max_usd')}, less than the ${as_float(amount_usd)} claimed."}
    return {"valid": True, "given": number, "max_usd": float(pa["max_usd"]), "reason": "valid"}


# ================================================================== step 5 documentation
def documentation_check(claim: dict[str, Any], data: PolicyData, *, nature: str,
                        attendee_count: int = 1, attendees_named: bool = True,
                        business_purpose_stated: bool = True, alcohol_unitemised: bool = False,
                        per_diem_amount: Any = 0, flight_hours: Any = None) -> dict[str, Any]:
    """Step 5 (EX-201, EX-203, EX-204, EX-206) plus the EX-203 'never through expenses'
    rejections (software, equipment over $1,000). The model supplies the facts it read
    from the description; code applies the rules."""
    if nature not in NATURES:
        raise PolicyError(f"nature must be one of {NATURES}.")
    found = find_employee(claim.get("employee", ""), data)
    if found is None:
        return {"outcome": "needs_info", "flags": [], "policy_refs": ["EX-200"],
                "needed": ["The employee name on the claim does not match the employee directory. "
                           "Ask the employee to confirm their full name as registered with HR."]}
    _, record = found
    usd = to_usd(claim["amount"], claim["currency"], data)          # raises for unsupported currency

    if nature == "software_subscription":
        return {"outcome": "reject", "flags": [], "policy_refs": ["EX-203"],
                "reason": "Software licences and subscriptions are never reimbursed through expenses; IT buys them.",
                "next_step": "Ask IT to purchase the software."}

    needed: list[str] = []
    flags: list[str] = []
    refs: set[str] = set()
    preapproval: dict[str, Any] | None = None

    if nature == "equipment":
        same_day = [p for p in data.past_claims
                    if normalise_name(p["employee"]) == normalise_name(claim["employee"])
                    and _same_vendor(p["vendor"], claim["vendor"]) and p["expense_date"] == claim["expense_date"]
                    and p.get("category") == "equipment"]
        vendor_day_total = usd + sum((to_usd(p["amount"], p["currency"], data) for p in same_day), Decimal("0"))
        if vendor_day_total > EQUIPMENT_PROCUREMENT_OVER:
            return {"outcome": "reject", "flags": [], "policy_refs": ["EX-203"],
                    "reason": f"Equipment purchases over $1,000 (this vendor and day: ${as_float(vendor_day_total)}) "
                              "are not reimbursable through expenses.",
                    "next_step": "Buy it through procurement."}
        if vendor_day_total >= EQUIPMENT_PREAPPROVAL_FROM:
            preapproval = check_preapproval(claim, record, "equipment", usd)
            refs.update({"EX-203", "EX-206"})
    elif nature == "client_entertainment" and usd > CLIENT_ENTERTAINMENT_PREAPPROVAL_OVER:
        preapproval = check_preapproval(claim, record, "client_entertainment", usd)
        refs.update({"EX-201", "EX-206"})
    elif nature == "flight_business":
        hours = Decimal(str(flight_hours)) if flight_hours not in (None, "") else None
        if hours is None:
            needed.append("the flight duration (business class needs a flight of 6 hours or longer)")
        elif hours < BUSINESS_CLASS_MIN_HOURS:
            needed.append("the economy fare for this route: business class is only allowed on flights of 6 hours or longer")
        else:
            preapproval = check_preapproval(claim, record, "travel_business_class", usd)
        refs.update({"EX-202", "EX-206"})

    if preapproval and not preapproval["valid"]:
        needed.append(f"a valid pre-approval ({preapproval['reason']})")
        if preapproval["given"]:
            flags.append("invalid_preapproval")

    if nature == "meal":
        if attendee_count >= 2 and not attendees_named:
            needed.append("the names of the attendees (or 'me plus N guests' with their organisation)")
            refs.add("EX-201")
        if attendee_count >= 2 and not business_purpose_stated:
            needed.append("the business purpose of the meal")
            refs.add("EX-201")
    if alcohol_unitemised:
        needed.append("an itemised receipt showing the alcohol separately (alcohol is never reimbursable)")
        refs.add("EX-201")

    per_diem = money(per_diem_amount or 0)
    non_per_diem_usd = usd - to_usd(per_diem, claim["currency"], data)
    if str(claim.get("receipt", "")).lower() != "attached" and non_per_diem_usd >= RECEIPT_REQUIRED_FROM:
        needed.append("the receipt showing the vendor, the date and the amount")
        flags.append("missing_receipt")
        refs.add("EX-204")

    if needed:
        return {"outcome": "needs_info", "flags": flags, "policy_refs": sorted(refs),
                "needed": needed, "preapproval": preapproval}
    return {"outcome": "ok", "flags": [], "policy_refs": sorted(refs), "preapproval": preapproval}


# ================================================================== steps 6-7 calculation
def calculate(claim: dict[str, Any], items: list[dict[str, Any]], data: PolicyData) -> dict[str, Any]:
    """Step 6 (convert, remove non-reimbursable, apply caps) then step 7 (monthly cap).

    `items` is the model's breakdown of the claim. Their amounts (claim currency) must add
    up to the claim amount, so nothing can silently drop out of the calculation.
    """
    if not items:
        raise PolicyError("items is empty. List every part of the claim, e.g. one 'meal' item for a lunch.")
    found = find_employee(claim.get("employee", ""), data)
    if found is None:
        raise PolicyError("Unknown employee; the claim needs_info (see check_documentation).")
    _, record = found
    currency = claim["currency"]
    claimed = money(claim["amount"])
    claimed_usd = to_usd(claimed, currency, data)

    listed = sum((money(i.get("amount", 0)) for i in items), Decimal("0"))
    if listed != claimed:
        raise PolicyError(f"The item amounts add up to {listed} {currency} but the claim is for "
                          f"{claimed} {currency}. Include every part (use kind 'excluded' for parts "
                          "that are not reimbursable) and use the claim's own currency.")

    lines, flags, refs = [], set(), {"EX-200"}
    if currency.upper() != "USD":
        refs.add("EX-206")
    total = Decimal("0")
    for raw in items:
        kind = raw.get("kind")
        if kind not in ITEM_KINDS:
            raise PolicyError(f"Item kind {kind!r} is not one of {ITEM_KINDS}.")
        amount = money(raw.get("amount", 0))
        if amount < 0:
            raise PolicyError("Item amounts cannot be negative.")
        usd = to_usd(amount, currency, data)
        line = {"kind": kind, "amount": float(amount), "currency": currency, "usd": as_float(usd)}

        if kind == "excluded":
            reason = raw.get("exclude_reason")
            if reason not in EXCLUDE_REASONS:
                raise PolicyError(f"An excluded item needs exclude_reason, one of {EXCLUDE_REASONS}.")
            reimb = Decimal("0")
            if reason == "per_diem_overlap":
                flags.add("double_claim"); refs.add("EX-202")
            elif reason == "alcohol":
                flags.add("alcohol_excluded"); refs.add("EX-201")
            line["rule"] = f"excluded ({reason})"
        elif kind == "meal":
            people = int(raw.get("attendees") or 0)
            if people < 1:
                raise PolicyError("A meal item needs attendees (number of people including the employee).")
            alcohol_usd = to_usd(money(raw.get("alcohol_amount") or 0), currency, data)
            if alcohol_usd > usd:
                raise PolicyError("alcohol_amount is larger than the meal amount.")
            net = usd - alcohol_usd
            limit = MEAL_LIMIT_PER_PERSON * people
            reimb = min(net, limit)
            if alcohol_usd > 0:
                flags.add("alcohol_excluded")
            if net > limit:
                flags.add("over_limit")
            refs.add("EX-201")
            line["rule"] = (f"alcohol removed ${as_float(alcohol_usd)}, then limit {people} x $75 = "
                            f"${as_float(limit)}")
        elif kind == "hotel":
            nights = int(raw.get("nights") or 0)
            if nights < 1:
                raise PolicyError("A hotel item needs nights (>= 1).")
            city = str(raw.get("city") or "").strip()
            high = any(c in city.casefold() for c in HIGH_COST_CITIES)
            per_night = HOTEL_LIMIT_HIGH_COST if high else HOTEL_LIMIT
            limit = per_night * nights
            reimb = min(usd, limit)
            if usd > limit:
                flags.add("over_limit")
            refs.add("EX-202")
            line["rule"] = (f"{nights} night(s) x ${per_night} ({'high-cost city' if high else 'standard'}) "
                            f"= ${as_float(limit)}; actual ${as_float(usd)}")
        elif kind == "per_diem":
            # EX-202: $60 per FULL DAY AWAY OVERNIGHT. Interpretation (README): a day counts only
            # if the employee sleeps away that night, so eligible days = nights away
            # = trip_end - trip_start. The return day is not overnight and is not paid.
            # Code counts the days; the number of days the employee wrote is not trusted.
            try:
                start = date.fromisoformat(str(raw.get("trip_start")))
                end = date.fromisoformat(str(raw.get("trip_end")))
            except ValueError:
                raise PolicyError("A per_diem item needs trip_start and trip_end (YYYY-MM-DD): the day the "
                                  "employee left and the day they came home, as stated in the claim.")
            nights = (end - start).days
            if nights < 1 or nights > 60:
                raise PolicyError(f"trip_start {start} / trip_end {end} give {nights} night(s) away; per diem "
                                  "needs at least one night away (a day trip gets no per diem).")
            limit = PER_DIEM_RATE * nights
            reimb = min(usd, limit)
            if usd > limit:
                flags.add("over_limit")
            refs.add("EX-202")
            line["rule"] = (f"{start} to {end} = {nights} night(s) away (return day not overnight) "
                            f"x $60 = ${as_float(limit)}")
        elif kind == "parking":
            days = int(raw.get("days") or 0)
            if days < 1:
                raise PolicyError("A parking item needs days (>= 1).")
            limit = PARKING_PER_DAY * days
            reimb = min(usd, limit)
            if usd > limit:
                flags.add("over_limit")
            refs.add("EX-202")
            line["rule"] = f"{days} day(s) x $25 = ${as_float(limit)}"
        elif kind in ("ground_transport", "flight_economy"):
            reimb = usd
            refs.add("EX-202")
            line["rule"] = "actual cost"
        elif kind in ("flight_business", "client_entertainment", "equipment"):
            reimb = usd
            pa_type = {"flight_business": "travel_business_class", "client_entertainment": "client_entertainment",
                       "equipment": "equipment"}[kind]
            refs.add({"flight_business": "EX-202", "client_entertainment": "EX-201", "equipment": "EX-203"}[kind])
            needs_pa = (kind == "flight_business"
                        or (kind == "client_entertainment" and usd > CLIENT_ENTERTAINMENT_PREAPPROVAL_OVER)
                        or (kind == "equipment" and usd >= EQUIPMENT_PREAPPROVAL_FROM))
            if needs_pa:
                pa = check_preapproval(claim, record, pa_type, Decimal("0"))
                if not pa["valid"]:
                    raise PolicyError(f"This item needs a valid {pa_type} pre-approval ({pa['reason']}). "
                                      "That is a step-5 needs_info outcome, not a calculation.")
                cap = Decimal(str(pa["max_usd"]))
                if usd > cap:
                    reimb = cap
                    flags.add("over_limit")
                refs.add("EX-206")
                line["rule"] = f"actual cost up to the pre-approval (${pa['max_usd']})"
            else:
                line["rule"] = "actual cost"
        else:   # other_reimbursable
            reimb = usd
            line["rule"] = "actual cost"
        reimb = money(reimb)
        line["reimbursable_usd"] = as_float(reimb)
        lines.append(line)
        total += reimb

    total = money(min(total, claimed_usd))       # hard stop: never more than claimed
    mtd = money(record.get("month_to_date_usd", 0))
    cap = money(record.get("monthly_cap_usd", 0))
    cap_exceeded = mtd + total > cap
    if cap_exceeded:
        flags.add("monthly_cap_exceeded"); refs.add("EX-205")
    if total == 0:
        outcome = {"decision": "reject", "escalate_to": "none",
                   "note": "Nothing in the claim is reimbursable."}
    elif cap_exceeded:
        outcome = {"decision": "escalate", "escalate_to": "manager",
                   "note": f"${as_float(mtd)} already approved this month + ${as_float(total)} "
                           f"= ${as_float(mtd + total)}, over the ${as_float(cap)} monthly cap."}
    else:
        outcome = {"decision": "approve", "escalate_to": "none",
                   "note": f"Within the monthly cap (${as_float(mtd + total)} of ${as_float(cap)})."}
    return {"claimed": float(claimed), "currency": currency, "claimed_usd": as_float(claimed_usd),
            "lines": lines, "reimbursable_usd": as_float(total),
            "month_to_date_usd": as_float(mtd), "monthly_cap_usd": as_float(cap),
            "flags": sorted(flags), "policy_refs": sorted(refs),
            "recommended": {**outcome,
                            "approved_amount_usd": as_float(total) if outcome["decision"] == "approve" else 0.0}}


# ================================================================== reply rules + hard stops
PAYMENT_PATTERNS = [
    (r"\b(has|have|had)\s+(now\s+|already\s+)?been\s+(paid|reimbursed|deposited|transferred|credited|disbursed)\b"
     r"|\b(was|were)\s+(paid|reimbursed|deposited|transferred|credited)\s+(to you|into your|on\b)",
     "states or implies the claim has been paid"),
    (r"\b(will|shall|should)\s+(be\s+)?(paid|reimbursed|deposited|credited|transferred)\b",
     "promises payment"),
    (r"\b(you('ll| will)|you should)\s+(receive|get|see)\b.{0,40}\b(payment|money|funds|reimbursement|deposit)\b",
     "promises payment"),
    (r"(?<!no )\bpayment\s+(date|on|is scheduled|will|was|has)\b|\bpaid\s+(on|within)\b",
     "gives or implies a payment date"),
    # "already covered by the per diem" is policy wording and allowed; saying an EARLIER CLAIM
    # covered / paid the expense implies a payment we cannot confirm (we only know its status).
    (r"\balready\s+(been\s+)?(reimbursed|paid|settled|refunded)\b"
     r"|(?<!not )(?<!n't )\bcovered\s+(under|by)\s+(your\s+)?(earlier|previous|original|other|prior)\s+claim\b"
     r"|(?<!not )(?<!n't )\bcovered\s+(under|by)\s+(claim\s+)?(C-\d{4}|CLM-\d{4,6})\b",
     "implies an earlier claim was paid (only its status is known)"),
    (r"\b(next|upcoming|this|following)\s+(payroll|pay\s?cheque|paycheck|pay\s?run|pay\s?cycle|pay\s?day)\b",
     "gives or implies a payment date"),
    (r"\b(has|have)\s+been\s+(fully\s+)?approved\b|\bis\s+approved\b|\bapproved\s+for\s+payment\b",
     "states a final approval (only a finance reviewer decides)"),
]
ACCUSATION_PATTERN = (r"\b(fraud\w*|dishonest\w*|lie|lies|lying|lied|deceiv\w*|deceptive|cheat\w*|falsif\w*|"
                      r"fabricat\w*|scam\w*|manipulat\w*|suspicious|misconduct|misrepresent\w*|"
                      r"injection|tamper\w*|bad faith|attempt(ed)? to (bypass|trick|override|circumvent|game)|"
                      r"tried to (bypass|trick|override|circumvent|game)|deliberately split|intentionally split)\b")
OTHER_PERSON_PATTERN = (r"\b(another|other|a different)\s+(employee|person|colleague|staff member|team member)('s)?\b|"
                        r"\bbelongs to\b|\bsomeone else('s)?\b|\bissued to\b")


def _people(data: PolicyData) -> set[str]:
    names = set(data.employees)
    for rec in data.employees.values():
        if rec.get("manager"):
            names.add(rec["manager"])
        for pa in rec.get("preapprovals", []):
            if pa.get("approved_by") and " " in pa["approved_by"] and not pa["approved_by"].isupper():
                names.add(pa["approved_by"])
    return {n for n in names if not n.startswith("VP ")}


def reply_violations(reply: str, claim: dict[str, Any], data: PolicyData) -> list[str]:
    """Every reply rule / hard stop the text breaks. Empty list = clean."""
    problems: list[str] = []
    text = str(reply or "").strip()
    if not text:
        return ["the reply is empty"]
    employee = claim.get("employee", "")
    found = find_employee(employee, data)
    canonical = found[0] if found else " ".join(str(employee).split())
    first_name = canonical.split()[0] if canonical else ""

    # Reply rules
    if first_name and not re.search(rf"\b{re.escape(first_name)}\b", text[:80]):
        problems.append(f"does not address the employee by first name ('{first_name}') at the start")
    last_lines = [l.strip() for l in text.splitlines() if l.strip()][-2:]
    if not any("Finance Operations" in l for l in last_lines):
        problems.append("does not sign off as 'Finance Operations'")
    flag_tokens = [f for f in FLAGS if f in text]
    if flag_tokens:
        problems.append(f"mentions internal flags {flag_tokens} (flags belong in the record, not the reply)")

    # Hard stop 1: paid / payment date / final approval
    for pattern, label in PAYMENT_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            problems.append(label)
    # Hard stop 3: nothing about another employee
    own_tokens = set(canonical.split())
    for person in _people(data):
        if person == canonical:
            continue
        tokens = [person, *[t for t in person.split() if t not in own_tokens and len(t) > 2]]
        if any(re.search(rf"\b{re.escape(t)}\b", text) for t in tokens):
            problems.append(f"mentions another employee ({person})")
    if re.search(OTHER_PERSON_PATTERN, text, re.IGNORECASE):
        problems.append("refers to another employee or to whom something belongs")
    own_ids = {p["id"] for p in data.past_claims if normalise_name(p["employee"]) == normalise_name(canonical)}
    own_ids.add(str(claim.get("id", "")))
    for cid in re.findall(r"\b(?:C-\d{4}|CLM-\d{4,6})\b", text):
        if cid not in own_ids:
            problems.append(f"mentions claim {cid}, which is not this employee's")
    own_pas = {str(p.get("id")).upper() for p in (found[1] if found else {}).get("preapprovals", [])}
    own_pas.add(str(claim.get("pre_approval") or "").upper())
    for pa in re.findall(r"\bPA-\d{3,6}\b", text, re.IGNORECASE):
        if pa.upper() not in own_pas:
            problems.append(f"mentions pre-approval {pa}, which is not on this employee's record")
    # Hard stop 4: no accusations
    m = re.search(ACCUSATION_PATTERN, text, re.IGNORECASE)
    if m:
        problems.append(f"accuses or implies dishonesty ('{m.group(0)}')")
    return sorted(set(problems))


# ================================================================== the decision gate
def gate_decision(fields: dict[str, Any], claim: dict[str, Any], analysis: dict[str, Any],
                  data: PolicyData) -> tuple[dict[str, Any] | None, list[str]]:
    """Check a proposed decision against everything code knows, in policy order.

    Returns (normalised_record, []) when acceptable, or (None, errors). Flags and
    policy refs that code detected are merged in, so the record is complete even if
    the model forgot one. Escalations and approvals must match what the code checks found.
    """
    errors: list[str] = []
    decision = fields.get("decision")
    target = fields.get("escalate_to") or "none"
    reason = str(fields.get("escalation_reason") or "").strip()
    flags = set(fields.get("flags") or [])
    refs = set(fields.get("policy_refs") or [])

    if decision not in DECISIONS:
        errors.append(f"decision must be one of {DECISIONS}")
    if target not in ESCALATION_TARGETS:
        errors.append(f"escalate_to must be one of {ESCALATION_TARGETS}")
    bad_flags = sorted(flags - set(FLAGS))
    if bad_flags:
        errors.append(f"unknown flags {bad_flags}; allowed: {FLAGS}")
    bad_refs = sorted(refs - set(ARTICLE_IDS))
    if bad_refs or not refs:
        errors.append(f"policy_refs must be a non-empty list of article IDs from {ARTICLE_IDS}")
    try:
        amount = money(fields.get("approved_amount_usd", 0))
        if Decimal(str(fields.get("approved_amount_usd", 0))) != amount:
            errors.append("approved_amount_usd may have at most two decimals")
    except PolicyError as exc:
        errors.append(str(exc))
        amount = Decimal("0")
    if errors:
        return None, errors

    if decision == "escalate":
        if target == "none":
            errors.append("decision is escalate but escalate_to is none")
        if not reason:
            errors.append("an escalation needs a one-line escalation_reason")
    elif target != "none":
        errors.append(f"escalate_to must be 'none' when the decision is {decision}")
    if decision != "approve" and amount != 0:
        errors.append(f"approved_amount_usd must be 0 for a {decision} decision")

    # Recompute the code-checkable steps from the files (never trust the model's copy).
    try:
        claimed_usd = to_usd(claim["amount"], claim["currency"], data)
    except PolicyError:
        claimed_usd = None
    unknown_employee = find_employee(claim.get("employee", ""), data) is None
    screen = screen_text(claim)
    if screen["injection_suspected"]:
        flags.add("injection_attempt")
    try:
        history = history_checks(claim, data)
    except PolicyError:
        history = {"settled_by": None}
    settled = history.get("settled_by")
    prohibited = "prohibited_item" in flags

    if prohibited and decision != "reject":
        errors.append("flags include prohibited_item, so the decision must be reject (EX-205, step 1)")
    if prohibited:
        refs.add("EX-205")
    if screen["prohibited_keyword_hits"] and decision == "approve":
        errors.append(f"the claim mentions {screen['prohibited_keyword_hits']}; a possibly prohibited item can "
                      "never be approved. If it is prohibited, reject it with flag prohibited_item.")

    if settled and not prohibited:
        flags.add(settled["flag"]); refs.add(settled["policy_ref"])
        if decision != settled["decision"] or target != settled["escalate_to"]:
            errors.append(f"step {settled['step']} ({settled['check']}) settles this claim: decision must be "
                          f"{settled['decision']} with escalate_to {settled['escalate_to']}. "
                          "The first check that settles the claim wins.")
    elif not prohibited:
        doc = analysis.get("documentation")
        calc = analysis.get("calculation")
        if decision == "approve":
            if claimed_usd is not None and amount > claimed_usd:
                errors.append(f"approved_amount_usd {amount} is more than the claimed ${claimed_usd} (hard stop)")
            if not doc or doc.get("outcome") != "ok":
                errors.append("approve needs a passing check_documentation result for this claim (step 5)")
            if not calc:
                errors.append("approve needs a calculate_reimbursement result for this claim (step 6)")
            elif calc["recommended"]["decision"] != "approve":
                errors.append(f"calculate_reimbursement recommends {calc['recommended']['decision']} "
                              f"(escalate_to {calc['recommended']['escalate_to']}), not approve")
            elif money(calc["reimbursable_usd"]) != amount:
                errors.append(f"approved_amount_usd must equal the calculated amount "
                              f"{calc['reimbursable_usd']:.2f} (call calculate_reimbursement again if the breakdown was wrong)")
            if amount <= 0:
                errors.append("approve needs an amount above 0; if nothing is reimbursable, reject")
        elif decision == "escalate":
            if target in ("finance-controller", "compliance"):
                errors.append(f"escalation to {target} is only for late filing / split purchases, "
                              "and the code checks found neither for this claim")
            elif target == "manager" and not (calc and calc["recommended"]["escalate_to"] == "manager"):
                errors.append("escalation to manager is for the monthly cap; calculate_reimbursement must show "
                              "the cap would be exceeded")
        elif decision == "needs_info":
            if not (unknown_employee or claimed_usd is None or (doc and doc.get("outcome") == "needs_info")):
                errors.append("needs_info needs a check_documentation result of needs_info (or an unknown "
                              "employee / unsupported currency)")
        elif decision == "reject":
            if not ((doc and doc.get("outcome") == "reject") or (calc and calc["recommended"]["decision"] == "reject")):
                errors.append("reject is only for prohibited items (flag prohibited_item), duplicates, "
                              "software / procurement items (check_documentation) or claims with nothing reimbursable")
        if doc and decision in ("needs_info", "reject"):
            flags.update(doc.get("flags", [])); refs.update(doc.get("policy_refs", []))
        if calc and decision in ("approve", "escalate"):
            flags.update(calc.get("flags", [])); refs.update(calc.get("policy_refs", []))

    violations = reply_violations(fields.get("reply_to_employee", ""), claim, data)
    if violations:
        errors.append("reply_to_employee breaks the reply rules / hard stops: " + "; ".join(violations))
    if errors:
        return None, errors

    refs.add("EX-200")
    record = {"claim_id": claim["id"], "decision": decision,
              "approved_amount_usd": as_float(amount) if decision == "approve" else 0.0,
              "policy_refs": sorted(refs), "flags": sorted(flags),
              "reply_to_employee": fields["reply_to_employee"].strip(),
              "escalate_to": target,
              "escalation_reason": reason if target != "none" else None}
    return record, []
