from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time
from functools import cache
from itertools import combinations, product

from bianliang.content.opening import REGULAR_KIND
from bianliang.planner.contract import is_in_park_meal_row
from bianliang.planning.availability import SHANGHAI, available_on, available_prices, available_program_inclusions
from bianliang.planning.facts import Facts, reference_eligible, usable
from bianliang.providers.coordinates import gcj02_point
from bianliang.requirements.fields import budget_categories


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
    def cheapest(audience):
        choices = [row for row in rules if row["audience"] == audience and row["unit"] in ("person", "ticket")]
        return min(choices, key=lambda row: (row["amount_minor"], row["price_rule_id"])) if choices else None

    # 按年龄分的成人、儿童、老人各按自己的票价；学生按学生票和自己年龄票里便宜的算，没有学生票时按年龄票。
    # 不知道学生是成人还是儿童，就先算在学生票省得少的那组里，估价宁高勿低（成人、儿童省得一样时先算成人）。
    breakdown = party["breakdown"]
    student, students = cheapest("student"), breakdown.get("student") or 0

    def for_students(own):
        return min((row for row in (own, student) if row), default=None,
                   key=lambda row: (row["amount_minor"], row["price_rule_id"]))

    def saving(audience):
        own = cheapest(audience)
        best = for_students(own)
        return own["amount_minor"] - best["amount_minor"] if own and best else 0

    # 某组里可能有不是学生的人（学生不一定都在这组），这组就必须有自己的票价，否则价格未知。
    for audience, other in (("adult", "child"), ("child", "adult")):
        count = breakdown.get(audience) or 0
        forced = max(0, students - (breakdown.get(other) or 0))
        if count > forced and cheapest(audience) is None:
            return unknown("audience_price_missing", "person", party["size"])
    studying = {}
    for audience in sorted(("adult", "child"), key=saving):
        studying[audience] = min(students, breakdown.get(audience) or 0)
        students -= studying[audience]
    total, identities = 0, []
    for audience in ("adult", "child", "senior"):
        count = breakdown.get(audience) or 0
        if not count:
            continue
        own = cheapest(audience)
        studied = studying.get(audience, 0)
        for selected, quantity in ((own, count - studied), (for_students(own), studied)):
            if not quantity:
                continue
            if selected is None:
                return unknown("audience_price_missing", "person", party["size"])
            if selected["price_rule_id"] not in identities:
                identities.append(selected["price_rule_id"])
            total += selected["amount_minor"] * quantity
    return {"amount_minor": total, "unit": "person", "quantity": party["size"], "known": True, "price_rule_ids": identities}


def ticket_targets(detail):
    show = [(kind, detail[f"{kind}_id"]) for kind in ("session", "program") if detail.get(f"{kind}_id")]
    return show or [("place", detail.get("place_id"))]


def ticket_available(ticket, day):
    upper = ticket.get("effective_to")
    return available_on(ticket, day) and (
        not upper or datetime.combine(day, time.min, SHANGHAI) < datetime.fromisoformat(upper)
    )


def opening_price_targets(detail):
    if detail.get("vendor_id") or detail.get("program_id") or detail.get("session_id") or not detail.get("opening_rule_id"):
        return []
    kind = REGULAR_KIND if detail.get("opening_basis") == "regular" else "opening_rule"
    return [(kind, rule_id) for rule_id in detail.get("opening_rule_ids") or [detail["opening_rule_id"]]]


def direct_price(facts, detail, day, party):
    # A day admission and an evening event can share a place and a business date.
    scoped = [price(facts, kind, identity, day, party) for kind, identity in opening_price_targets(detail)]
    scoped = [cost for cost in scoped if cost.get("reason") != "price_rules_missing"]
    if scoped:
        first = scoped[0]
        if any((cost["amount_minor"], cost["unit"], cost["known"]) !=
               (first["amount_minor"], first["unit"], first["known"]) for cost in scoped[1:]):
            return unknown("ticket_price_conflict", "person", party["size"])
        return first
    vendor = detail.get("vendor_id")
    targets = [("vendor", vendor)] if vendor else ticket_targets(detail)
    if detail.get("session_id") and not vendor:
        targets.insert(1, ("show_session", detail["session_id"]))
    costs = [price(facts, kind, identity, day, party) for kind, identity in targets]
    return next((cost for cost in costs if cost["known"]), costs[0])


def held_tickets(snapshot):
    held = defaultdict(set)
    for commitment in snapshot.get("commitments", []):
        if commitment["kind"] == "held_ticket":
            held[commitment["date"]].add(commitment["ticket_product_id"])
    return held


@dataclass(frozen=True)
class TicketCandidate:
    ticket: str | None
    price: dict | None
    validity_days: int = 1
    held: bool = False
    covers: tuple[str, ...] = ()


def ticket_coverage(facts):
    products = facts.rows.get("ticket_product", {})
    coverage = defaultdict(set)
    for row in facts.rows.get("ticket_coverage", {}).values():
        if usable(row) and reference_eligible(products.get(row["ticket_product_id"])):
            coverage[row["covered_type"], row["covered_id"]].add(row["ticket_product_id"])
    return coverage


def covering_tickets(coverage, detail):
    return set().union(*(coverage.get(target, ()) for target in ticket_targets(detail)))


def match_program_inclusion(inclusions, parent_ticket):
    def resolve(rows):
        if not rows:
            return None, None
        statuses = {row["inclusion_status"] for row in rows}
        if len(statuses) != 1:
            return "conflict", None
        chosen = min(rows, key=lambda row: row["inclusion_id"])
        return chosen["inclusion_status"], chosen

    if parent_ticket is not None:
        specific = [row for row in inclusions if row.get("ticket_product_id") == parent_ticket]
        if specific:
            return resolve(specific)
    generic = [row for row in inclusions if row.get("ticket_product_id") is None]
    return resolve(generic)


def program_inclusion_status(facts, detail, day, parent_ticket):
    program_id = detail.get("program_id")
    if not program_id:
        return None, None
    inclusions = available_program_inclusions(facts, program_id, day)
    if not inclusions:
        return None, None
    return match_program_inclusion(inclusions, parent_ticket)


def program_included_by_parent(facts, detail, day, parent_ticket):
    status, inclusion = program_inclusion_status(facts, detail, day, parent_ticket)
    return inclusion if status == "included_in_park_ticket" else None


def ticket_explicitly_excluded(status, inclusion, ticket):
    return ticket is not None and (
        status == "conflict"
        or (status == "separate_ticket" and inclusion is not None and inclusion.get("ticket_product_id") == ticket)
    )


def ticket_candidates(facts, detail, day, party, held, *, coverage, prices, children_details=()):
    """Keep coverage for activated passes even when purchase is unavailable."""
    if detail.get("vendor_id"):
        return [TicketCandidate(None, direct_price(facts, detail, day, party))]
    children = [(identity, child, covering_tickets(coverage, child)) for identity, child in children_details]
    direct_covers = tuple(
        identity for identity, child, _ in children if program_included_by_parent(facts, child, day, None)
    )
    candidates = [TicketCandidate(None, direct_price(facts, detail, day, party), covers=direct_covers)]
    products = facts.rows.get("ticket_product", {})
    covering = covering_tickets(coverage, detail)
    if detail.get("program_id"):
        own_inclusions = available_program_inclusions(facts, detail["program_id"], day)
        if own_inclusions:
            covering = {
                ticket for ticket in covering
                if not ticket_explicitly_excluded(*match_program_inclusion(own_inclusions, ticket), ticket)
            }
    available = {ticket for ticket in covering if ticket_available(products[ticket], day)}
    held_set = available & held
    for ticket in sorted(covering):
        cost = None
        if ticket in available:
            if (ticket, day) not in prices:
                prices[ticket, day] = price(facts, "ticket_product", ticket, day, party)
            cost = prices[ticket, day]
        covered_children = []
        for identity, child, child_tickets in children:
            status, inclusion = program_inclusion_status(facts, child, day, ticket)
            if ticket_explicitly_excluded(status, inclusion, ticket):
                continue
            if ticket in child_tickets or status == "included_in_park_ticket":
                covered_children.append(identity)
        candidates.append(TicketCandidate(ticket, cost, products[ticket].get("validity_days", 1), ticket in held_set,
                                          tuple(covered_children)))
    return candidates


@dataclass
class TicketVisit:
    item: dict
    parent: str | None
    direct: dict
    covering: set[str]
    available: set[str]
    held: tuple[str, ...] = ()
    inclusions: tuple[dict, ...] = ()
    paid_in_full: bool = False


def payment_targets(item):
    if item.get("covered_items"):
        return item["covered_items"]
    target = item.get("item_id") or item.get("payment_item_id")
    return [target] if target else []


def active_payments(records):
    from types import SimpleNamespace
    from bianliang.expenses.service import effective_payments

    return list(effective_payments([SimpleNamespace(**record) for record in records]).values()) if records else []


def paid_items(expense_context):
    """有付款（扣掉退款后仍大于 0）记在名下的素材项：这类店不作备选（总纲第 6 节 VA1）。"""
    return sorted({payment.effective.covered_item_id for payment in active_payments((expense_context or {}).get("records", []))
                   if payment.net_minor > 0 and payment.effective.covered_item_id})


def has_full_ticket_payment(item, payments):
    if item.get("category") != "tickets":
        return False
    targets = payment_targets(item)
    if not targets:
        return False
    return any(
        payment.net_minor > 0
        and payment.effective.payment_scope == "full"
        and payment.effective.category == "tickets"
        and (not payment.effective.covered_dates
             or item["date"] in {str(day) for day in payment.effective.covered_dates})
        and payment.effective.covered_item_id
        and payment.effective.covered_item_id in targets
        for payment in payments
    )


def ticket_charge_owners(visits, purchases):
    owners = {}

    def assign(ticket, seen):
        eligible = [index for index, visit in enumerate(visits)
                    if not visit.held and ticket in visit.available and index not in seen]
        for index in sorted(eligible, key=owners.__contains__):
            seen.add(index)
            if index not in owners or assign(owners[index], seen):
                owners[index] = ticket
                return True
        return False

    return owners if all(assign(ticket, set()) for ticket in purchases) else None


class TicketCosts:
    """Start validity on first use and keep activated passes after sales end.

    Prefer fewer unknowns, then lower estimated cost. Estimates intentionally
    precede hard-budget category filters and prepaid offsets used by the solver.
    """

    def __init__(self, facts, party):
        self.validity = {}
        self.coverage = ticket_coverage(facts)
        self.prices = {}
        self.free = {"amount_minor": 0, "unit": "person", "quantity": party["size"], "known": True}
        self.facts = facts
        self.party = party

    def visit(self, item, detail, day, parent, held, *, paid_in_full=False):
        direct, *candidates = ticket_candidates(self.facts, detail, day, self.party, held,
                                               coverage=self.coverage, prices=self.prices)
        self.validity.update((candidate.ticket, candidate.validity_days) for candidate in candidates)
        covering = {candidate.ticket for candidate in candidates}
        available = {candidate.ticket for candidate in candidates if candidate.price is not None}
        held_tickets_for_visit = tuple(candidate.ticket for candidate in candidates if candidate.held)
        inclusions = tuple(available_program_inclusions(self.facts, detail["program_id"], day)) if detail.get("program_id") else ()
        return TicketVisit(item, parent, direct.price, covering, available, held_tickets_for_visit, inclusions, paid_in_full)

    def active_on(self, active, day):
        return {ticket: start for ticket, start in active.items() if (day - start).days < self.validity[ticket]}

    def visit_cost(self, visit, day, active, purchase, parent, *, parent_paid_in_full=False, chosen_held=None):
        parent_known = bool(parent and parent["known"])
        parent_held = bool(parent and parent.get("reason") == "held_ticket")
        parent_valid = parent_known or parent_paid_in_full
        parent_ticket = parent.get("ticket_product_id") if parent_known else None
        credential_ticket = parent_ticket if (not parent_paid_in_full or parent_held) else None
        status, inclusion = (
            match_program_inclusion(visit.inclusions, credential_ticket)
            if parent_valid and visit.inclusions else (None, None)
        )
        if purchase:
            return {**self.prices[purchase, day], "ticket_product_id": purchase}
        if status == "conflict":
            return unknown("ticket_inclusion_conflict", "person", self.party["size"])
        if credential_ticket in visit.covering and not ticket_explicitly_excluded(status, inclusion, credential_ticket):
            start = active.get(credential_ticket)
            if start is None or start == day:
                return {**self.free, "covered_by": credential_ticket, "reason": "included_in_park_ticket"}
        if status == "included_in_park_ticket":
            return {**self.free, "covered_by": credential_ticket or visit.parent,
                    "reason": "included_in_park_ticket", "inclusion_id": inclusion["inclusion_id"]}
        if visit.held:
            held_ticket = chosen_held if chosen_held in visit.held else visit.held[0]
            return {**self.free, "ticket_product_id": held_ticket, "reason": "held_ticket", "label": "已持票"}
        if visit.direct["amount_minor"] == 0:
            return visit.direct
        excluded_parent = parent_ticket if (parent_paid_in_full and not parent_held) else None
        eligible_active = {
            key: start for key, start in active.items()
            if key in visit.covering
            and key != excluded_parent
            and not ticket_explicitly_excluded(*match_program_inclusion(visit.inclusions, key), key)
        }
        ticket = min(eligible_active.keys(), key=lambda key: (eligible_active[key], key), default=None)
        if ticket:
            start = active[ticket]
            charged = self.prices[ticket, start]
            cost = {**self.free, "unit": charged["unit"], "quantity": charged["quantity"],
                    "covered_by": ticket, "reason": "included_in_ticket", "ticket_product_id": ticket}
            if self.validity[ticket] > 1:
                cost.update(reason="included_in_multiday_ticket", ticket_first_date=str(start))
            return cost
        if not visit.direct["known"] and visit.available:
            ticket = min((key for key in visit.available if not self.prices[key, day]["known"]), default=None)
            if ticket:
                return {**self.prices[ticket, day], "ticket_product_id": ticket}
        return visit.direct

    def _day_costs_with_held(self, visits, day, active, owners, held_choices):
        result = {}
        by_id = {visit.item["activity_id"]: visit for visit in visits}
        for index, visit in enumerate(visits):
            parent = result.get(visit.parent)
            parent_visit = by_id.get(visit.parent)
            cost = self.visit_cost(
                visit, day, active, owners.get(index), parent,
                parent_paid_in_full=bool(parent_visit and parent_visit.paid_in_full),
                chosen_held=held_choices.get(index),
            )
            result[visit.item["activity_id"]] = {**visit.item, **cost}
        return list(result.values())

    def day_costs(self, visits, day, active, owners):
        parent_ids = {visit.parent for visit in visits if visit.parent}
        multi_held = [
            (index, visit.held) for index, visit in enumerate(visits)
            if len(visit.held) > 1 and visit.item["activity_id"] in parent_ids
        ]
        if not multi_held:
            return self._day_costs_with_held(visits, day, active, owners, {})
        best = None
        indices = [index for index, _ in multi_held]
        for combo in product(*(tickets for _, tickets in multi_held)):
            rows = self._day_costs_with_held(visits, day, active, owners, dict(zip(indices, combo)))
            score = (sum(not row["known"] for row in rows), sum(row["amount_minor"] or 0 for row in rows), combo)
            if best is None or score < best[0]:
                best = score, rows
        return best[1]

    def greedy(self, days, day, active, candidates):
        def score(purchases):
            owners = ticket_charge_owners(days[0][1], purchases)
            if owners is None:
                return None
            opened = {**active, **dict.fromkeys(purchases, day)}
            rows = [item for date_key, visits in days for item in self.day_costs(
                visits, date_key, self.active_on(opened, date_key), owners if date_key == day else {})]
            return cost_score(rows, purchases)

        best, chosen = score(()), ()
        for ticket in sorted(candidates, key=lambda key: (self.prices[key, day]["amount_minor"], key)):
            attempt = tuple(sorted((*chosen, ticket)))
            candidate = score(attempt)
            if candidate is not None and candidate < best:
                best, chosen = candidate, attempt
        return chosen

    def solve(self, visits_by_day):
        days = sorted(visits_by_day.items())
        candidates = [set().union(*(visit.available for visit in visits if not visit.held)) for _, visits in days]
        future_coverage = [set().union(*(visit.covering for _, visits in days[index:] for visit in visits))
                           for index in range(len(days))]

        @cache
        def search(index, active_key):
            if index == len(days):
                return (0, 0, 0, ()), []
            day, visits = days[index]
            active = dict(active_key)
            options = sorted(ticket for ticket in candidates[index] - active.keys() if self.prices[ticket, day]["known"])
            longest = max((self.validity[ticket] for ticket in candidates[index]), default=1)
            window = set().union(*(pool for (later, _), pool in zip(days[index:], candidates[index:])
                                   if (later - day).days < longest))
            greedy = len(window) > 8
            subsets = [self.greedy(days[index:], day, active, options)] if greedy else (
                subset for size in range(len(options) + 1) for subset in combinations(options, size)
            )
            best = None
            for purchases in subsets:
                owners = ticket_charge_owners(visits, purchases)
                if owners is None:
                    continue
                opened = {**active, **dict.fromkeys(purchases, day)}
                rows = self.day_costs(visits, day, opened, owners)
                next_active = ()
                if index + 1 < len(days):
                    next_active = tuple(sorted((ticket, start) for ticket, start in self.active_on(opened, days[index + 1][0]).items()
                                               if ticket in future_coverage[index + 1]))
                suffix, later_rows = search(index + 1, next_active)
                current = cost_score(rows, purchases)
                score = (current[0] + suffix[0], current[1] + suffix[1], current[2] + suffix[2],
                         tuple(sorted(current[3] + suffix[3])))
                if best is None or score < best[0]:
                    if greedy:
                        rows = [{**row, "ticket_search": "greedy"} for row in rows]
                    best = score, rows + later_rows
            return best

        return search(0, ())[1]


def cost_score(rows, purchases):
    return (sum(not row["known"] for row in rows), sum(row["amount_minor"] or 0 for row in rows),
            len(purchases), purchases)


def is_in_park_meal(activity):
    return is_in_park_meal_row(activity)


def in_park_dining_cost(facts, facilities, day, quantity):
    priced = []
    for facility in facilities:
        if not available_on(facility, day):
            continue
        identity = facility["facility_id"]
        rules = [row for row in available_prices(facts, "facility", identity, day)
                 if row["unit"] == "person" and row["currency"] == "CNY"
                 and row.get("audience") in (None, "all", "general") and row["amount_minor"] >= 0]
        if rules:
            selected = min(rules, key=lambda row: (-row["amount_minor"], row["price_rule_id"]))
            priced.append({"facility_id": identity, "name": facility["name"], "amount_minor": selected["amount_minor"],
                           "price_rule_id": selected["price_rule_id"]})
    if not priced:
        return unknown("in_park_dining_price_missing", "person", quantity)
    amounts = [row["amount_minor"] for row in priced]
    return {"amount_minor": max(amounts) * quantity, "unit": "person", "quantity": quantity, "known": True,
            "price_rule_ids": [row["price_rule_id"] for row in priced],
            "in_park_dining": {"min_per_person_minor": min(amounts), "max_per_person_minor": max(amounts),
                               "facilities": priced}}


def frozen_in_park_dining_cost(detail, quantity):
    return detail.get("in_park_dining_cost") or unknown("in_park_dining_price_missing", "person", quantity)


def activity_costs(snapshot, activities):
    facts = Facts(snapshot["facts"])
    party = snapshot["document"]["party"]["value"]
    payments = active_payments((snapshot.get("expense_context") or {}).get("records", []))
    tickets = TicketCosts(facts, party)
    held = held_tickets(snapshot)
    by_day = defaultdict(list)
    items = {}
    ordered = sorted(activities, key=lambda row: (row["date"] or snapshot["date"], row["parent_activity_id"] is not None))
    for row in ordered:
        identity, day = row["activity_id"], date.fromisoformat(row["date"] or snapshot["date"])
        detail = snapshot["activity_details"][identity]
        in_park_meal = is_in_park_meal(row)
        category = "food" if in_park_meal or detail.get("vendor_id") else "tickets"
        item = {"activity_id": identity, "item_id": row["item_id"], "date": str(day), "category": category}
        if len(row.get("satisfies_items") or []) > 1:
            item["covered_items"] = row["satisfies_items"]
        elif row["item_id"] is None and detail.get("payment_item_id"):
            item["payment_item_id"] = detail["payment_item_id"]
        items[identity] = item
        if in_park_meal:
            item.update(frozen_in_park_dining_cost(detail, party["size"]))
        elif category == "food":
            item.update(direct_price(facts, detail, day, party))
        else:
            by_day[day].append(tickets.visit(
                item, detail, day, row["parent_activity_id"], held[str(day)],
                paid_in_full=has_full_ticket_payment(item, payments),
            ))
    items.update((item["activity_id"], item) for item in tickets.solve(by_day))
    return list(items.values())


def prepare_costs(snapshot, rows):
    # Ticket selection depends on the selected sessions; freeze its evidence before solving.
    details = [snapshot["activity_details"][row["activity_id"]] for row in snapshot["activities"]
               if not is_in_park_meal(row)]
    covered = {target for row in details for target in ticket_targets(row)}
    targets = covered | {("vendor", row.get("vendor_id")) for row in details}
    targets.update(target for row in details for target in opening_price_targets(row))
    targets |= {("show_session", identity) for kind, identity in covered if kind == "session"}
    ticket_ids = {row["ticket_product_id"] for row in rows.get("ticket_coverage", {}).values()
                  if (row["covered_type"], row["covered_id"]) in covered}
    targets |= {("ticket_product", identity) for identity in ticket_ids}
    program_ids = {row["program_id"] for row in details if row.get("program_id")}
    inclusions = {key: row for key, row in rows.get("program_ticket_inclusion", {}).items()
                  if row.get("program_id") in program_ids}
    selected = {"ticket_product": {key: row for key, row in rows.get("ticket_product", {}).items() if key in ticket_ids},
                "ticket_coverage": {key: row for key, row in rows.get("ticket_coverage", {}).items() if row["ticket_product_id"] in ticket_ids},
                "price_rule": {key: row for key, row in rows.get("price_rule", {}).items()
                               if (row["object_type"], row["object_id"]) in targets},
                **({"program_ticket_inclusion": inclusions} if inclusions else {})}
    prices = set(selected["price_rule"])
    selected["evidence"] = {key: row for key, row in rows.get("evidence", {}).items()
                            if (row["object_type"], row["object_id"]) in targets
                            or (row["object_type"] == "price_rule" and row["object_id"] in prices)
                            or (row["object_type"] == "program_ticket_inclusion" and row["object_id"] in inclusions)}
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
    if mode in ("walk", "open_endpoint"):
        return {"amount_minor": 0, "unit": "person", "quantity": party["size"], "known": True}
    source = estimate["source_ref"]
    cost = source.get("modes", {}).get(mode, {}).get("cost") or source.get("cost")
    if cost is None:
        return unknown("transfer_price_missing", "vehicle" if mode in ("taxi", "drive") else "person",
                       1 if mode in ("taxi", "drive") else party["size"])
    quantity = party["size"] if cost["unit"] == "person" else 1
    if not cost["known"] or cost.get("amount_minor") is None or cost["unit"] not in ("person", "vehicle"):
        return unknown("transfer_price_missing", cost["unit"], quantity)
    return {"amount_minor": cost["amount_minor"] * quantity, "unit": cost["unit"], "quantity": quantity, "known": True}


VENDOR_AVERAGE = "vendor_average"
INCLUDED_IN_VENDOR_MEAL = "included_in_vendor_meal"
VENDOR_MEAL_GAP_MINUTES = 30


def share_vendor_meals(snapshot, days, items):
    """店家价格是平台人均参考（一顿饭的人均），不是单品价：同一天在同一家店连着吃的几样只收一次人均。

    只看按天排好的顺序：中间没有别的项目、前后相隔不超过 30 分钟才算同一顿；第一项照常按人均计价，
    后面几项记 0 并注明已含在同店人均里。用户 2026-11-29 同意（第一楼三狠汤、杏仁茶各收一次人均）。
    """
    by_id = {row["activity_id"]: row for row in items if row.get("activity_id")}
    for day in days:
        meal = None
        for row in day["activities"]:
            if row["kind"] in ("rest", "unknown"):
                continue
            cost = by_id.get(row["activity_id"])
            vendor = snapshot["activity_details"].get(row["activity_id"], {}).get("vendor_id")
            if not vendor or cost is None or cost["category"] != "food" or is_in_park_meal(row):
                meal = None
                continue
            if cost["known"] and cost.get("unit") == "person":
                cost["price_basis"] = VENDOR_AVERAGE
            gap = (row["start"] - meal["end"]) if meal and isinstance(row.get("start"), int) and isinstance(meal["end"], int) else 0
            if meal and meal["vendor"] == vendor and gap <= VENDOR_MEAL_GAP_MINUTES:
                cost.update(amount_minor=0, known=True, reason=INCLUDED_IN_VENDOR_MEAL, shared_with=meal["activity_id"])
                cost.pop("price_rule_ids", None)
                cost.pop("price_basis", None)
                meal["end"] = row.get("end")
                continue
            meal = ({"vendor": vendor, "end": row.get("end"), "activity_id": row["activity_id"]}
                    if cost.get("price_basis") == VENDOR_AVERAGE else None)
    return items


def cost_items(snapshot, days):
    party = snapshot["document"]["party"]["value"]
    activities = [row for day in days for row in day["activities"] if row["kind"] != "rest" and row["kind"] != "unknown"]
    items = share_vendor_meals(snapshot, days, activity_costs(snapshot, activities))
    for day in days:
        for index, leg in enumerate(day["transfers"]):
            items.append({"transfer": f"{day['date']}:{index}", "date": day["date"], "category": "local_transport",
                          **transfer_cost(leg["estimate"], party)})
    if snapshot.get("replan"):
        # 重排时只算这次换过的晚上；上一版没有的晚上（缩短后又延长、重新算进行程的住宿）和换了住处的晚上也要算，不然漏计。
        from bianliang.planning.replan import changed_stays

        context = snapshot["replan"]
        based = {row["night"] for row in context["base"]["costs"]["items"] if "night" in row}
        eligible = set(context["scope"].get("overnight_nights", [])) | changed_stays(context, snapshot.get("overnights", []), priced=True) | {
            row["night_date"] for row in snapshot.get("overnights", []) if row["night_date"] not in based}
    else:
        eligible = {day["date"] for day in days[:-1]}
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
        items.append({"night": overnight["night_date"], "date": overnight["night_date"], "category": "lodging",
                      "stay": stay_key(overnight["place"]), **cost})
    return items


def stay_key(place):
    """记下是哪家住宿：资料库地点的编号、名字和位置（先统一换成高德坐标，再取到小数点后 4 位，约十米）。
    住宿付款记在哪家名下靠它认（总纲第 7 节 LP1）；迁移 0032 抄了一份，改这里要一起改。"""
    point = None
    if place.get("lat") is not None and place.get("lon") is not None:
        converted = gcj02_point(place["lon"], place["lat"], place.get("coordinate_system"))
        point = (f"{converted[1]:.4f},{converted[0]:.4f}" if converted else
                 f"{place.get('coordinate_system')}:{float(place['lat']):.4f},{float(place['lon']):.4f}")
    return {"place_id": place.get("place_id") or None, "label": (place.get("label") or "").strip() or None, "point": point}


# 旧付款看不出付款时那晚是哪家（迁移 0032 补记）：任何住宿都对不上，那晚的住宿照算待付（宁多算不少算）。
UNKNOWN_STAY = {"unknown": True}
# 付款时那晚还没定住宿：抵那晚之后定的任何住宿。新记的住宿付款每晚都明确记下，没记的（旧版程序记的）不抵。
UNCHOSEN_STAY = {"unchosen": True}


def same_stay(payment, item):
    # 住宿付款只抵付款时那晚定的那家；换了别家，旧付款照算已花，新住宿的钱另算待付。付款时那晚还没定住宿的，
    # 照旧按日期抵。认不出付款或费用项是哪家住宿时不抵。两边都是资料库地点时比编号；两边都有位置时位置和名字都要一样；
    # 一边是资料库地点、另一边是没有编号的地图位置时认不准，不抵；其余一边只有名字时同名就算同一家
    # （先只存了名字、后来补了位置或选了资料库里的这家）。
    bound = (getattr(payment.effective, "covered_stays", None) or {}).get(item["date"])
    if bound is None or bound.get("unknown"):
        return False
    if bound.get("unchosen"):
        return True
    stay = item.get("stay")
    if stay is None:
        return False
    if bound.get("place_id") and stay.get("place_id"):
        return bound["place_id"] == stay["place_id"]
    if bound.get("point") and stay.get("point"):
        return bound["point"] == stay["point"] and bound.get("label") == stay.get("label")
    if (bound.get("place_id") and stay.get("point")) or (stay.get("place_id") and bound.get("point")):
        return False
    return bound.get("label") is not None and bound.get("label") == stay.get("label")


def with_stays(items, overnights, days=()):
    # 早先版本的住宿费用项没记是哪家：按那版正式行程各天实际写着的住宿补上，那天没写时才看当时记下的住宿
    # （早先只重排几天时，两者可能不一致，费用跟着正式行程算）。
    stays = {row["night_date"]: stay_key(row["place"]) for row in overnights or []}
    stays.update({day["date"]: stay_key(day["overnight"]["place"]) for day in days or []
                  if (day.get("overnight") or {}).get("place")})
    return [{**item, "stay": stays[item["night"]]} if "night" in item and "stay" not in item and item["night"] in stays
            else item for item in items]


def apply_payments(items, records):
    payments = active_payments(records)
    for item in items:
        targets = payment_targets(item)
        matching = [payment for payment in payments if payment.net_minor > 0 and payment.effective.category == item["category"]
                    and (not payment.effective.covered_dates
                         or item["date"] in {str(day) for day in payment.effective.covered_dates})
                    and ((payment.effective.covered_item_id
                          and payment.effective.covered_item_id in targets)
                         or (item["category"] == "lodging" and payment.effective.covered_dates
                             and item["date"] in {str(day) for day in payment.effective.covered_dates}
                             and same_stay(payment, item)))]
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
            "unknown_count": sum(not item["known"] for item in items), "by_category": categories,
            **({"ticket_search": "greedy"} if any(item.get("ticket_search") == "greedy" for item in items) else {})}


def candidate_costs(snapshot, days):
    items = cost_items(snapshot, days)
    if snapshot.get("replan"):
        from bianliang.planning.replan import changed_stays, preserved

        context = snapshot["replan"]
        identities = {row["activity_id"] for row in preserved(context)
                      if context["states"].get(row["activity_id"], {}).get("state") != "skipped"}
        dates = context["scope"]["dates"]
        retired_dates = context.get("retired_dates", [])
        last_date = snapshot["document"]["dates"]["value"]["end_date"]
        changed_nights = set(context["scope"].get("overnight_nights", [])) | changed_stays(context, snapshot.get("overnights", []), priced=True)
        base = context["base"]
        base_items = with_stays(base["costs"]["items"], context.get("base_preparation", {}).get("overnights"),
                                base.get("days") or [base["day"]] if base.get("days") or base.get("day") else ())
        items.extend(before_payment(row) for row in base_items if row.get("activity_id") in identities
                     or (row.get("date") not in retired_dates and row.get("night") != last_date
                         and (row["night"] not in changed_nights if "night" in row else row.get("date") not in dates)))
        items = list({str((row.get("activity_id"), row.get("transfer"), row.get("night"))): row for row in items}.values())
    return summarize(apply_payments(items, (snapshot.get("expense_context") or {}).get("records", [])))


def planner_costs(snapshot):
    from bianliang.expenses.calculation import calculate

    document = snapshot["document"]
    party = document["party"]["value"]
    records = (snapshot.get("expense_context") or {}).get("records", [])
    payments = active_payments(records)
    budget = calculate(document, records)
    hard = document["budget"].get("strength") == "hard"
    categories = set(budget_categories(budget["included_categories"])) if hard else None
    facts = Facts(snapshot["facts"])
    details = snapshot["activity_details"]
    children = {}
    for activity in snapshot["activities"]:
        if not is_in_park_meal(activity):
            children.setdefault(activity["parent_activity_id"], []).append(activity["activity_id"])
    days = [{"date": day["date"], "activities": [], "transfers": []} for day in snapshot["days"]]
    fixed = candidate_costs(snapshot, days)["items"]
    held = held_tickets(snapshot)
    coverage = ticket_coverage(facts)
    prices = {}
    options = {}
    purchase_dates = defaultdict(set)
    for row in sorted(snapshot["activities"], key=lambda row: row["date"] or snapshot["date"]):
        identity = row["activity_id"]
        if is_in_park_meal(row):
            cost = frozen_in_park_dining_cost(details[identity], party["size"])
            options[identity] = [{"ticket": None, "known_minor": included_cost({**cost, "category": "food"}, categories),
                                  "covers": [], "price_known": cost["known"]}]
            continue
        detail = details[identity]
        day = date.fromisoformat(row["date"] or snapshot["date"])
        category = "food" if detail.get("vendor_id") else "tickets"
        direct, *candidates = ticket_candidates(
            facts, detail, day, party, held[str(day)], coverage=coverage, prices=prices,
            children_details=((child, details[child]) for child in children.get(identity, [])),
        )
        available = [candidate for candidate in candidates if candidate.price is not None]
        held_options = [candidate for candidate in available if candidate.held]
        if held_options:
            priced = held_options
        else:
            known = [candidate for candidate in [*available, direct] if candidate.price["known"]]
            priced = known or available or [direct]
        options[identity] = []
        covered = (
            {"covered_items": row["satisfies_items"]} if len(row.get("satisfies_items") or []) > 1
            else ({"payment_item_id": detail["payment_item_id"]} if row["item_id"] is None and detail.get("payment_item_id") else {})
        )
        row_item = {"item_id": row["item_id"], **covered, "date": str(day), "category": category}
        paid_in_full = has_full_ticket_payment(row_item, payments)
        for candidate in priced:
            item = {"known": True, "amount_minor": 0} if candidate.held else candidate.price
            cost = apply_payments([{**item, **row_item}], records)[0]
            if paid_in_full and not candidate.held:
                covers = list(direct.covers)
            else:
                covers = list(candidate.covers) if item["known"] else []
            options[identity].append({"ticket": candidate.ticket, "known_minor": included_cost(cost, categories),
                                      "validity_days": candidate.validity_days,
                                      "held": candidate.held,
                                      "price_known": item["known"],
                                      "covers": covers})
            if candidate.ticket and item["known"] and not candidate.held:
                purchase_dates[candidate.ticket].add(day)
        if not held_options:
            for candidate in candidates:
                if candidate.price is not None and candidate.price["known"]:
                    continue
                if any(0 < (day - start).days < candidate.validity_days for start in purchase_dates[candidate.ticket]):
                    options[identity].append({"ticket": candidate.ticket, "known_minor": 0,
                                              "validity_days": candidate.validity_days, "reuse_only": True,
                                              "covers": list(direct.covers) if paid_in_full else list(candidate.covers)})
    for leg in snapshot["transfers"]:
        leg["known_cost_minor"] = included_cost({**transfer_cost(leg, party), "category": "local_transport"}, categories)
    return {"activity_options": options, "fixed_minor": sum(included_cost(item, categories) for item in fixed),
            "remaining_minor": budget["remaining_minor"] if hard else None}


def included_cost(item, categories):
    return (item["amount_minor"] or 0) if categories is None or item["category"] in categories else 0
