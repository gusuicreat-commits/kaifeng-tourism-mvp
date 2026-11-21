from types import SimpleNamespace

from bianliang.expenses.service import _cap, _totals, effective_payments
from bianliang.requirements.fields import budget_categories


def calculate(document, records, costs=None):
    budget = document["budget"]
    value = budget["value"] if budget["state"] == "value" else None
    categories = budget_categories(value.get("categories") if value else None)
    if value is not None:
        budget = {**budget, "value": {**value, "categories": categories}}
    rows = [SimpleNamespace(**row) for row in records]
    paid, excluded, outstanding, unknown = _totals(effective_payments(rows), categories)
    cap, reason = _cap(document)
    spent = paid + outstanding
    available = cap
    if value and value["mode"] == "remaining":
        baseline_paid, _, baseline_outstanding, _ = _totals(
            effective_payments(rows, through=value["baseline_expense_revision"]), categories)
        spent -= baseline_paid + baseline_outstanding
        available = value["amount_minor"]
    remaining = available - spent if available is not None else None
    pending_items = [row for row in costs["items"] if row["category"] in categories] if costs is not None else None
    known_pending = sum(row["amount_minor"] or 0 for row in pending_items) if pending_items is not None else None
    unknown_pending = [row for row in pending_items if not row["known"]] if pending_items is not None else []
    complete = costs is not None and not unknown_pending and not unknown
    estimated = {"state": "unknown", "reason": "no_candidate", "known_count": 0} if pending_items is None else {
        "state": "known" if not unknown_pending else "unknown", "reason": None,
        "known_total_minor": known_pending, "known_count": len(pending_items) - len(unknown_pending),
        "unknown_count": len(unknown_pending), "items": pending_items,
    }
    within = complete and remaining is not None and known_pending <= remaining
    return {"budget": budget, "cap_minor": cap, "cap_unknown_reason": reason, "included_categories": categories,
            "paid_included_minor": paid, "paid_excluded_by_category": excluded, "known_outstanding_minor": outstanding,
            "unknown_outstanding": unknown, "remaining_minor": remaining, "estimated_pending": estimated,
            "estimated_total_minor": paid + outstanding + known_pending if known_pending is not None else None,
            "complete": complete, "can_claim_within_hard_budget": within,
            "budget_exceeded": remaining is not None and (remaining < 0 or (known_pending or 0) > remaining)}
