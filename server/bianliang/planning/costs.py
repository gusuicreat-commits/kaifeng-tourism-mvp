from datetime import date

from bianliang.planning.availability import available_on, available_prices
from bianliang.planning.facts import Facts, usable


FULL_PRICE_NO_BREAKDOWN = "full_price_no_breakdown"


def unknown(reason, unit="unknown", quantity=1):
    return {"amount_minor": None, "unit": unit, "quantity": quantity, "known": False, "reason": reason}


def price(facts, kind, identity, day, party):
    rules = available_prices(facts, kind, identity, day)
    rules = [row for row in rules if row["currency"] == "CNY"]
    if not rules:
        return unknown("price_rules_missing")
    generic = [row for row in rules if row["audience"] in (None, "all", "general")]
    if generic:
        selected = min(generic, key=lambda row: (row["amount_minor"], row["price_rule_id"]))
        quantity = party["size"] if selected["unit"] in ("person", "ticket") else 1
        if selected["unit"] not in ("person", "ticket", "vehicle", "group", "room_night", "item", "serving"):
            return unknown("price_unit_unknown", selected["unit"])
        return {"amount_minor": selected["amount_minor"] * quantity, "unit": selected["unit"], "quantity": quantity,
                "known": True, "price_rule_ids": [selected["price_rule_id"]]}
    if not party.get("breakdown"):
        per_person = [row for row in rules if row["unit"] in ("person", "ticket")]
        if not per_person:
            return unknown("party_breakdown_needed", "person", party["size"])
        adult = [row for row in per_person if row["audience"] == "adult"]
        if adult:
            selected = min(adult, key=lambda row: (row["amount_minor"], row["price_rule_id"]))
        else:
            selected = min(per_person, key=lambda row: (-row["amount_minor"], row["price_rule_id"]))
        return {"amount_minor": selected["amount_minor"] * party["size"], "unit": selected["unit"],
                "quantity": party["size"], "known": True, "price_rule_ids": [selected["price_rule_id"]],
                "estimate_basis": FULL_PRICE_NO_BREAKDOWN, "reason": FULL_PRICE_NO_BREAKDOWN}
    total, identities = 0, []
    for audience, count in party["breakdown"].items():
        if not count:
            continue
        choices = [row for row in rules if row["audience"] == audience and row["unit"] in ("person", "ticket")]
        if not choices:
            return unknown("audience_price_missing", "person", party["size"])
        selected = min(choices, key=lambda row: (row["amount_minor"], row["price_rule_id"]))
        identities.append(selected["price_rule_id"])
        total += selected["amount_minor"] * count
    return {"amount_minor": total, "unit": "person", "quantity": party["size"], "known": True, "price_rule_ids": identities}


def covers(facts, ticket, detail):
    targets = {("place", detail.get("place_id")), ("program", detail.get("program_id")), ("session", detail.get("session_id"))}
    return any(usable(row) and (row["covered_type"], row["covered_id"]) in targets
               for row in facts.find("ticket_coverage", ticket_product_id=ticket))


def tickets_for(facts, detail, day):
    return [identity for identity, ticket in facts.rows.get("ticket_product", {}).items()
            if available_on(ticket, day) and covers(facts, identity, detail)]


def choose_ticket(facts, detail, children, day, party):
    tickets = tickets_for(facts, detail, day)
    if not tickets:
        return None
    def score(ticket):
        cost = price(facts, "ticket_product", ticket, day, party)
        return (-sum(covers(facts, ticket, child) for child in children),
                not cost["known"], cost["amount_minor"] if cost["known"] else 0, ticket)
    return min(tickets, key=score)


def activity_costs(snapshot, activities):
    facts = Facts(snapshot["facts"])
    party = snapshot["document"]["party"]["value"]
    details = snapshot["activity_details"]
    selected = {row["activity_id"]: row for row in activities}
    result = {}
    for row in sorted(activities, key=lambda row: row["parent_activity_id"] is not None):
        identity, day = row["activity_id"], date.fromisoformat(row["date"] or snapshot["date"])
        detail = details[identity]
        category = "food" if detail.get("vendor_id") else "tickets"
        item = {"activity_id": identity, "item_id": row["item_id"], "date": str(day), "category": category}
        held = {c["ticket_product_id"] for c in snapshot.get("commitments", [])
                if c["kind"] == "held_ticket" and c["date"] == str(day)}
        parent = result.get(row["parent_activity_id"])
        if parent and parent.get("ticket_product_id") and covers(facts, parent["ticket_product_id"], detail):
            result[identity] = {**item, "amount_minor": 0, "unit": "person", "quantity": party["size"], "known": True,
                                "covered_by": parent["ticket_product_id"], "reason": "included_in_park_ticket"}
            continue
        children = [details[a["activity_id"]] for a in selected.values() if a["parent_activity_id"] == identity]
        held_options = sorted(held.intersection(tickets_for(facts, detail, day))) if category == "tickets" else []
        ticket = held_options[0] if held_options else choose_ticket(facts, detail, children, day, party) if category == "tickets" else None
        if ticket is not None and ticket in held:
            cost = {"amount_minor": 0, "unit": "person", "quantity": party["size"], "known": True,
                    "reason": "held_ticket", "label": "已持票"}
        elif ticket:
            cost = price(facts, "ticket_product", ticket, day, party)
        else:
            cost = price(facts, "vendor" if category == "food" else "place",
                         detail.get("vendor_id") or detail.get("place_id"), day, party)
        previous = next((item for item in result.values() if ticket and item.get("ticket_product_id") == ticket
                         and item["date"] == str(day)), None)
        if previous and ticket not in held:
            cost = {"amount_minor": 0, "unit": previous["unit"], "quantity": previous["quantity"], "known": True,
                    "covered_by": ticket, "reason": "included_in_ticket"}
        result[identity] = {**item, **cost, **({"ticket_product_id": ticket} if ticket else {})}
    return list(result.values())


def prepare_costs(snapshot, rows):
    # Ticket selection depends on the selected sessions; freeze its evidence before solving.
    details = snapshot["activity_details"].values()
    targets = {("place", row.get("place_id")) for row in details} | {("vendor", row.get("vendor_id")) for row in details}
    covered = {("place", row.get("place_id")) for row in details} | {("program", row.get("program_id")) for row in details}
    covered |= {("session", row.get("session_id")) for row in details}
    ticket_ids = {row["ticket_product_id"] for row in rows.get("ticket_coverage", {}).values()
                  if (row["covered_type"], row["covered_id"]) in covered}
    targets |= {("ticket_product", identity) for identity in ticket_ids}
    selected = {"ticket_product": {key: row for key, row in rows.get("ticket_product", {}).items() if key in ticket_ids},
                "ticket_coverage": {key: row for key, row in rows.get("ticket_coverage", {}).items() if row["ticket_product_id"] in ticket_ids},
                "price_rule": {key: row for key, row in rows.get("price_rule", {}).items()
                               if (row["object_type"], row["object_id"]) in targets}}
    prices = set(selected["price_rule"])
    selected["evidence"] = {key: row for key, row in rows.get("evidence", {}).items()
                            if (row["object_type"], row["object_id"]) in targets
                            or (row["object_type"] == "price_rule" and row["object_id"] in prices)}
    source_ids = {row["source_id"] for row in selected["evidence"].values()}
    selected["source"] = {key: row for key, row in rows.get("source", {}).items() if key in source_ids}
    for kind, records in selected.items():
        snapshot["facts"].setdefault(kind, {}).update(records)
    items = activity_costs(snapshot, snapshot["activities"])
    by_id = {row["activity_id"]: row for row in items}
    for activity in snapshot["activities"]:
        cost = by_id[activity["activity_id"]]
        activity["cost"] = {key: cost[key] for key in ("amount_minor", "unit", "known", "quantity", "reason", "covered_by") if key in cost}
        if cost.get("reason") in ("party_breakdown_needed", FULL_PRICE_NO_BREAKDOWN):
            snapshot["gaps"].append({"field": "party", "reason": "party_breakdown_needed", "kind": "user_info",
                                      "object_type": "trip", "object_id": snapshot["input_snapshot_id"], "date": activity["date"],
                                      "requirement": "advisory", "item_id": activity["item_id"]})


def transfer_cost(estimate, party):
    if estimate is None:
        return unknown("transfer_price_missing")
    mode = estimate["mode"]
    source = estimate["source_ref"]
    cost = source.get("modes", {}).get(mode, {}).get("cost") or source.get("cost")
    if cost is None:
        return unknown("transfer_price_missing", "vehicle" if mode in ("taxi", "drive") else "person",
                       1 if mode in ("taxi", "drive") else party["size"])
    quantity = party["size"] if cost["unit"] == "person" else 1
    if not cost["known"] or cost.get("amount_minor") is None or cost["unit"] not in ("person", "vehicle"):
        return unknown("transfer_price_missing", cost["unit"], quantity)
    return {"amount_minor": cost["amount_minor"] * quantity, "unit": cost["unit"], "quantity": quantity, "known": True}


def cost_items(snapshot, days):
    party = snapshot["document"]["party"]["value"]
    activities = [row for day in days for row in day["activities"] if row["kind"] != "rest" and row["kind"] != "unknown"]
    items = activity_costs(snapshot, activities)
    for day in days:
        for index, leg in enumerate(day["transfers"]):
            items.append({"transfer": f"{day['date']}:{index}", "date": day["date"], "category": "local_transport",
                          **transfer_cost(leg["estimate"], party)})
    eligible = (snapshot["replan"]["scope"].get("overnight_nights", []) if snapshot.get("replan")
                else {day["date"] for day in days[:-1]})
    for overnight in snapshot.get("overnights", []):
        if overnight["night_date"] not in eligible:
            continue
        quote = overnight["quote"]
        cost = {"amount_minor": quote.get("amount_minor"), "unit": "room_night", "quantity": 1,
                "known": bool(quote.get("known"))}
        if not cost["known"]:
            cost.update(unknown("lodging_quote_missing", "room_night"))
        elif quote.get("price_basis"):
            cost["price_basis"] = quote["price_basis"]
        items.append({"night": overnight["night_date"], "date": overnight["night_date"], "category": "lodging", **cost})
    return items


def apply_payments(items, records):
    from types import SimpleNamespace
    from bianliang.expenses.service import effective_payments

    payments = effective_payments([SimpleNamespace(**record) for record in records]).values()
    for item in items:
        matching = [payment for payment in payments if payment.net_minor > 0 and payment.effective.category == item["category"]
                    and (not payment.effective.covered_dates or item["date"] in payment.effective.covered_dates)
                    and ((payment.effective.covered_item_id and payment.effective.covered_item_id == item.get("item_id"))
                         or (item["category"] == "lodging" and payment.effective.covered_dates
                             and item["date"] in payment.effective.covered_dates))]
        if not matching:
            continue
        item["covered_by_expense_id"] = matching[0].original.expense_id
        item["estimated_before_payment_minor"] = item["amount_minor"]
        if item.get("reason"):
            item["reason_before_payment"] = item["reason"]
        # Explicit outstanding balances are included once by the shared budget calculation.
        item.update(amount_minor=0, known=True, reason="covered_by_expense")
    return items


def before_payment(item):
    estimate = dict(item)
    if estimate.pop("covered_by_expense_id", None):
        amount = estimate.pop("estimated_before_payment_minor", None)
        estimate.update(amount_minor=amount, known=amount is not None)
        reason = estimate.pop("reason_before_payment", None)
        estimate.pop("reason", None)
        if reason:
            estimate["reason"] = reason
    return estimate


def summarize(items):
    categories = {}
    for item in items:
        category = categories.setdefault(item["category"], {"known_total_minor": 0, "known_count": 0, "unknown_count": 0})
        category["known_total_minor"] += item["amount_minor"] or 0
        category["known_count"] += item["known"]
        category["unknown_count"] += not item["known"]
    return {"items": items, "known_total_minor": sum(item["amount_minor"] or 0 for item in items),
            "known_count": sum(category["known_count"] for category in categories.values()),
            "full_price_estimate_count": sum(item.get("estimate_basis") == FULL_PRICE_NO_BREAKDOWN for item in items),
            "unknown_count": sum(not item["known"] for item in items), "by_category": categories}


def candidate_costs(snapshot, days):
    items = cost_items(snapshot, days)
    if snapshot.get("replan"):
        from bianliang.planning.replan import preserved

        context = snapshot["replan"]
        identities = {row["activity_id"] for row in preserved(context)
                      if context["states"].get(row["activity_id"], {}).get("state") != "skipped"}
        dates = context["scope"]["dates"]
        changed_nights = context["scope"].get("overnight_nights", [])
        items.extend(before_payment(row) for row in context["base"]["costs"]["items"] if row.get("activity_id") in identities
                     or row.get("date") not in dates or ("night" in row and row["night"] not in changed_nights))
        items = list({str((row.get("activity_id"), row.get("transfer"), row.get("night"))): row for row in items}.values())
    return summarize(apply_payments(items, (snapshot.get("expense_context") or {}).get("records", [])))


def planner_costs(snapshot):
    from bianliang.expenses.calculation import calculate

    document = snapshot["document"]
    party = document["party"]["value"]
    records = (snapshot.get("expense_context") or {}).get("records", [])
    budget = calculate(document, records)
    hard = document["budget"].get("strength") == "hard"
    categories = set(budget["included_categories"]) if hard else None
    facts = Facts(snapshot["facts"])
    details = snapshot["activity_details"]
    children = {}
    for activity in snapshot["activities"]:
        children.setdefault(activity["parent_activity_id"], []).append(activity["activity_id"])
    days = [{"date": day["date"], "activities": [], "transfers": []} for day in snapshot["days"]]
    fixed = candidate_costs(snapshot, days)["items"]
    options = {}
    for row in snapshot["activities"]:
        identity = row["activity_id"]
        detail = details[identity]
        day = date.fromisoformat(row["date"] or snapshot["date"])
        vendor = detail.get("vendor_id")
        category = "food" if vendor else "tickets"
        tickets = tickets_for(facts, detail, day) if not vendor else []
        held = {item["ticket_product_id"] for item in snapshot.get("commitments", [])
                if item["kind"] == "held_ticket" and item["date"] == str(day)}
        held_options = sorted(held.intersection(tickets))
        priced = [(ticket, price(facts, "ticket_product", ticket, day, party)) for ticket in tickets]
        priced.sort(key=lambda pair: (not pair[1]["known"], pair[1]["amount_minor"] or 0, pair[0]))
        if held_options:
            priced = [(held_options[0], {"known": True, "amount_minor": 0})]
        if not priced:
            priced = [(None, price(facts, "vendor" if vendor else "place", vendor or detail.get("place_id"), day, party))]
        options[identity] = []
        for ticket, item in priced:
            cost = apply_payments([{**item, "item_id": row["item_id"], "date": str(day), "category": category}], records)[0]
            options[identity].append({"ticket": ticket, "known_minor": included_cost(cost, categories),
                                      "covers": [child for child in children.get(identity, [])
                                                 if ticket and covers(facts, ticket, details[child])]})
    for leg in snapshot["transfers"]:
        leg["known_cost_minor"] = included_cost({**transfer_cost(leg, party), "category": "local_transport"}, categories)
    return {"activity_options": options, "fixed_minor": sum(included_cost(item, categories) for item in fixed),
            "remaining_minor": budget["remaining_minor"] if hard else None}


def included_cost(item, categories):
    return (item["amount_minor"] or 0) if categories is None or item["category"] in categories else 0
