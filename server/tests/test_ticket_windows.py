from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from ortools.sat.python import cp_model
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from bianliang.planner.contract import CostOption
from bianliang.planner.scoring import known_cost
from bianliang.planning.costs import activity_costs, summarize
from tests.conftest import run_command


FIRST_DAY = date(2026, 11, 20)


class Tickets:
    def __init__(self):
        self.rows = []
        self.facts = {"ticket_product": {}, "ticket_coverage": {}, "price_rule": {}, "source": {"source": {}}, "evidence": {}}
        self.snapshot = {"date": str(FIRST_DAY), "document": {"party": {"value": {"size": 2, "breakdown": {"adult": 2}}}},
                         "activity_details": {}, "facts": self.facts}

    def visit(self, identity, place, offset=0, parent=None, **detail):
        self.rows.append({"activity_id": identity, "item_id": identity, "parent_activity_id": parent,
                          "date": str(FIRST_DAY + timedelta(days=offset))})
        self.snapshot["activity_details"][identity] = {"place_id": place, **detail}

    def price(self, kind, identity, amount):
        price_id = f"{kind}:{identity}"
        self.facts["price_rule"][price_id] = {"price_rule_id": price_id, "object_type": kind, "object_id": identity,
                                             "currency": "CNY", "amount_minor": amount, "unit": "person", "audience": "adult"}
        self.facts["evidence"][price_id] = {"object_type": "price_rule", "object_id": price_id, "source_id": "source"}

    def ticket(self, identity, amount, targets, validity_days=1, **rules):
        self.facts["ticket_product"][identity] = {"validity_days": validity_days, **rules}
        for kind, target in targets:
            self.facts["ticket_coverage"][f"{identity}:{kind}:{target}"] = {
                "ticket_product_id": identity, "covered_type": kind, "covered_id": target}
        if amount is not None:
            self.price("ticket_product", identity, amount)

    def costs(self):
        return activity_costs(self.snapshot, self.rows)


def test_djmh_ticket_covers_revisit_until_fourth_day():
    data = Tickets()
    data.visit("day-4", "qms", 3)
    data.visit("day-2", "qms", 1)
    data.visit("show", "qms", parent="day-1", program_id="djmh", session_id="show-session")
    data.visit("day-1", "qms")
    data.ticket("qms-ticket", 12000, [("place", "qms")])
    data.ticket("djmh-ticket", 24900, [("place", "qms"), ("program", "djmh")], 3)
    first, show, revisit, expired = data.costs()
    assert first["activity_id"] == "day-1" and first["amount_minor"] == 49800
    assert show["amount_minor"] == 0 and show["reason"] == "included_in_park_ticket"
    assert revisit["amount_minor"] == 0 and revisit["reason"] == "included_in_multiday_ticket"
    assert revisit["ticket_first_date"] == str(FIRST_DAY) and revisit["covered_by"] == "djmh-ticket"
    assert expired["amount_minor"] == 24000 and expired["ticket_product_id"] == "qms-ticket"


@pytest.mark.parametrize("visits,expected", [
    ([("wall", 0)], [8000]),
    ([("wss", 0), ("wall", 0), ("pagoda", 0)], [20000, 0, 0]),
    ([("wss", 0), ("wall", 1)], [20000, 0]),
    ([("wss", 1), ("wall", 3)], [20000, 0]),
])
def test_pass_competes_with_direct_prices_across_its_window(visits, expected):
    data = Tickets()
    for place, amount in [("wss", 10000), ("wall", 4000), ("pagoda", 3000)]:
        data.price("place", place, amount)
    data.ticket("pass", 10000, [("place", place) for place in ("wss", "wall", "pagoda")], 3)
    for place, offset in visits:
        data.visit(place, place, offset)
    costs = data.costs()
    assert [row["amount_minor"] for row in costs] == expected
    if len(visits) == 1:
        assert "ticket_product_id" not in costs[0]
    else:
        assert costs[-1]["reason"] == "included_in_multiday_ticket"
        assert costs[-1]["ticket_first_date"] == costs[0]["date"]


def test_activated_pass_remains_valid_after_its_purchase_window_closes():
    data = Tickets()
    data.visit("first", "park")
    data.visit("second", "park", 1)
    data.visit("fourth", "park", 3)
    data.ticket("pass", 10000, [("place", "park")], 3, effective_to="2026-11-21T00:00:00+08:00")
    data.price("place", "park", 12000)
    assert [row["amount_minor"] for row in data.costs()] == [20000, 0, 24000]


def test_equal_price_uses_fewer_tickets_then_ticket_id():
    data = Tickets()
    for place in ("one", "two"):
        data.visit(place, place)
        data.ticket(f"single-{place}", 1000, [("place", place)])
    for identity in ("z-pass", "a-pass"):
        data.ticket(identity, 2000, [("place", "one"), ("place", "two")])
    first, second = data.costs()
    assert first["ticket_product_id"] == second["covered_by"] == "a-pass"
    assert second["reason"] == "included_in_ticket"


def test_unknown_ticket_is_only_a_fallback_and_stays_unknown():
    data = Tickets()
    data.visit("known", "known")
    data.visit("unknown", "unknown")
    data.ticket("unknown-pass", None, [("place", "known"), ("place", "unknown")], 3)
    data.price("place", "known", 4000)
    known, missing = data.costs()
    assert known["amount_minor"] == 8000 and "ticket_product_id" not in known
    assert missing["ticket_product_id"] == "unknown-pass" and missing["amount_minor"] is None and not missing["known"]


def test_greedy_purchase_is_marked_above_eight_candidates():
    data = Tickets()
    data.visit("first", "park")
    data.visit("next", "park", 1)
    data.price("place", "park", 15000)
    for index in range(9):
        data.ticket(f"pass-{index}", 10000 + index * 100, [("place", "park")], 3)
    costs = summarize(data.costs())
    assert costs["ticket_search"] == "greedy"
    assert costs["known_total_minor"] == 20000 and costs["items"][0]["ticket_product_id"] == "pass-0"


@pytest.mark.parametrize("validity_days,first_use,expected", [
    (1, "purchase", 49000), (3, "purchase", 21000), (3, "held", 28000), (3, "unknown", 28000),
])
def test_planner_charges_first_use_and_reopens_after_expiration(validity_days, first_use, expected):
    cp = cp_model.CpModel()
    amounts = {"day-4": 1000, "day-2": 28000, "day-1": 20000 if first_use == "purchase" else 0}
    rows = [SimpleNamespace(activity_id=identity, parent_activity_id=None) for identity in amounts]
    options = {identity: [CostOption(ticket="pass", known_minor=amount, validity_days=validity_days,
                                    held=first_use == "held" and identity == "day-1",
                                    price_known=first_use != "unknown" or identity != "day-1")]
               for identity, amount in amounts.items()}
    model = SimpleNamespace(cp=cp, intervals={}, object_dates={}, problem=SimpleNamespace(
        activities=rows, day=SimpleNamespace(date=FIRST_DAY),
        cost_rules=SimpleNamespace(activity_options=options, fixed_minor=0)))
    for offset in (0, 1, 3):
        identity = f"day-{offset + 1}"
        model.object_dates[identity] = FIRST_DAY + timedelta(days=offset)
        model.intervals[identity] = SimpleNamespace(present=cp.new_bool_var(identity))
        cp.add(model.intervals[identity].present == 1)
    cost = known_cost(model)
    solver = cp_model.CpSolver()
    assert solver.solve(cp) == cp_model.OPTIMAL
    assert solver.value(cost) == expected


def test_validity_migration_backfills_existing_tickets_and_downgrades(database_factory):
    with database_factory() as url:
        run_command(["-m", "alembic", "upgrade", "0018_agent_model_calls"], url)
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                connection.execute(text("""INSERT INTO ticket_products
                    (ticket_product_id, name, planning_status, validation_status, rights_status, business_status)
                    VALUES ('existing', 'Existing', 'reference', 'unverified', 'internal_only', 'active')"""))
            run_command(["-m", "alembic", "upgrade", "head"], url)
            with engine.connect() as connection:
                assert connection.scalar(text("SELECT validity_days FROM ticket_products")) == 1
                with pytest.raises(IntegrityError):
                    connection.execute(text("UPDATE ticket_products SET validity_days = 0"))
            run_command(["-m", "alembic", "downgrade", "0018_agent_model_calls"], url)
            assert "validity_days" not in {column["name"] for column in inspect(engine).get_columns("ticket_products")}
            with engine.connect() as connection:
                assert connection.scalar(text("SELECT ticket_product_id FROM ticket_products")) == "existing"
        finally:
            engine.dispose()
