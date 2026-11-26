from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from ortools.sat.python import cp_model

from bianliang.planner.contract import CostRules
from bianliang.planner.scoring import known_cost
from bianliang.planning.costs import activity_costs, planner_costs, prepare_costs
from tests.test_ticket_windows import Tickets


def solver_ticket_total(data, *, excluded=(), expected_tickets=None):
    trip_start = date.fromisoformat(data.snapshot["date"])
    dates = {row["activity_id"]: date.fromisoformat(row["date"]) for row in data.rows}
    trip_length = (max(dates.values()) - trip_start).days + 1
    snapshot = {
        **data.snapshot,
        "document": {"budget": {"state": "unset"}, **data.snapshot["document"]},
        "activities": data.rows,
        "days": [{"date": str(trip_start + timedelta(days=offset))} for offset in range(trip_length)],
        "transfers": [],
    }
    rules = CostRules.model_validate(planner_costs(snapshot))
    cp = cp_model.CpModel()
    parents = {row["parent_activity_id"] for row in data.rows}
    intervals = {}
    for index, row in enumerate(data.rows):
        identity = row["activity_id"]
        start = 540 + 30 * index
        duration = 120 if identity in parents else 30
        present = cp.new_bool_var(identity)
        cp.add(present == (identity not in excluded))
        intervals[identity] = SimpleNamespace(present=present, start=cp.new_constant(start),
                                              end=cp.new_constant(start + duration))
    problem = SimpleNamespace(activities=[SimpleNamespace(**row) for row in data.rows],
                              day=SimpleNamespace(date=trip_start), cost_rules=rules)
    cost = known_cost(SimpleNamespace(cp=cp, problem=problem, intervals=intervals, object_dates=dates))
    cp.minimize(cost)
    solver = cp_model.CpSolver()
    assert solver.solve(cp) == cp_model.OPTIMAL
    if expected_tickets:
        selected = {variable.name for index, variable in enumerate(cp.proto.variables)
                    if variable.name.startswith("ticket:") and solver.boolean_value(cp.get_bool_var_from_proto_index(index))}
        for identity, ticket in expected_tickets.items():
            assert [option.ticket for index, option in enumerate(rules.activity_options[identity])
                    if f"ticket:{identity}:{index}" in selected] == [ticket]
    return solver.value(cost)


def plan_ticket_total(data):
    return sum(row["amount_minor"] for row in activity_costs(data.snapshot, data.rows)
               if row["category"] == "tickets" and row["known"])


def test_direct_city_wall_price():
    data = Tickets()
    data.visit("wall", "wall")
    data.price("place", "wall", 4000)

    assert solver_ticket_total(data) == plan_ticket_total(data) == 8000


@pytest.mark.parametrize("basis,kind", [("regular", "regular_opening_rule"), ("dated", "opening_rule")])
def test_selected_admission_window_prices_are_frozen_and_used_by_both_estimates(basis, kind):
    data = Tickets()
    data.price("place", "park", 9900)
    for slot, amount in (("day", 6500), ("night", 9000)):
        data.visit(slot, "park", opening_basis=basis, opening_rule_id=slot,
                   opening_rule_ids=[slot, "common-hours"])
        data.price(kind, slot, amount)
    data.snapshot.update(activities=data.rows, facts={}, gaps=[])
    prepare_costs(data.snapshot, data.facts)
    assert [r["cost"]["amount_minor"] for r in data.rows] == [13000, 18000]
    assert solver_ticket_total(data) == plan_ticket_total(data) == 31000


def test_conflicting_rules_for_one_window_do_not_fall_back_to_a_cheaper_park_price():
    data = Tickets()
    data.visit("visit", "park", opening_rule_id="a", opening_rule_ids=["a", "b"])
    data.price("place", "park", 3000)
    for rule, amount in (("a", 6500), ("b", 9000)):
        data.price("opening_rule", rule, amount)
    row, = activity_costs(data.snapshot, data.rows)
    assert row["amount_minor"] is None and row["reason"] == "ticket_price_conflict"


def test_same_day_pass_covers_wansui_mountain_wall_and_iron_pagoda():
    data = Tickets()
    direct_prices = {"wss": 10000, "wall": 4000, "pagoda": 3000}
    for place, amount in direct_prices.items():
        data.visit(place, place)
        data.price("place", place, amount)
    data.ticket("wss-pass", 10000, [("place", place) for place in direct_prices])

    assert solver_ticket_total(data) == plan_ticket_total(data) == 20000


def test_qingming_park_ticket_includes_dongjing_menghua():
    data = Tickets()
    data.visit("park", "qms")
    data.visit("show", "qms", parent="park", program_id="djmh")
    data.price("place", "qms", 12000)
    data.ticket("djmh-pass", 24900, [("place", "qms"), ("program", "djmh")], 3)

    assert solver_ticket_total(data) == plan_ticket_total(data) == 49800


def test_multiday_pass_covers_two_days_from_first_use():
    data = Tickets()
    data.visit("first", "qms")
    data.visit("second", "qms", 1)
    data.ticket("pass", 10000, [("place", "qms")], 3)

    assert solver_ticket_total(data) == plan_ticket_total(data) == 20000


def test_held_ticket_has_zero_charge():
    data = Tickets()
    data.visit("park", "qms")
    data.price("place", "qms", 12000)
    data.ticket("pass", None, [("place", "qms")], 3)
    data.snapshot["commitments"] = [
        {"kind": "held_ticket", "ticket_product_id": "pass", "date": data.snapshot["date"]},
    ]

    assert solver_ticket_total(data) == plan_ticket_total(data) == 0


@pytest.mark.parametrize("offsets,expected", [((2, 3), 10000), ((0, 2, 3), 20000)])
def test_multiday_pass_reopens_only_after_first_use_window_expires(offsets, expected):
    data = Tickets()
    data.snapshot["document"]["party"]["value"] = {"size": 1, "breakdown": {"adult": 1}}
    for offset in reversed(offsets):
        data.visit(f"day-{offset + 1}", "qms", offset)
    data.ticket("pass", 10000, [("place", "qms")], 3)

    assert solver_ticket_total(data) == plan_ticket_total(data) == expected


@pytest.mark.parametrize("offset,expected", [(1, 10000), (3, 22000)])
def test_activated_pass_after_sales_end_respects_validity(offset, expected):
    data = Tickets()
    data.snapshot["document"]["party"]["value"] = {"size": 1, "breakdown": {"adult": 1}}
    data.visit("first", "qms")
    data.visit("later", "qms", offset)
    data.price("place", "qms", 12000)
    data.ticket("pass", 10000, [("place", "qms")], 3,
                effective_to=f"{data.rows[1]['date']}T00:00:00+08:00")

    assert solver_ticket_total(data) == plan_ticket_total(data) == expected


@pytest.mark.parametrize("amount", [0, 10000])
def test_reuse_only_requires_a_selected_purchase_even_when_it_costs_zero(amount):
    data = Tickets()
    data.snapshot["document"]["party"]["value"] = {"size": 1, "breakdown": {"adult": 1}}
    data.visit("first", "qms")
    data.visit("second", "qms", 1)
    data.price("place", "qms", 12000)
    data.ticket("pass", amount, [("place", "qms")], 3,
                effective_to=f"{data.rows[1]['date']}T00:00:00+08:00")

    assert solver_ticket_total(data) == plan_ticket_total(data) == amount
    assert solver_ticket_total(data, excluded={"first"}) == 12000


@pytest.mark.parametrize("bundle_price,selected_ticket", [(15000, None), (10000, "djmh-pass")])
def test_park_and_show_choose_lower_total_then_more_coverage(bundle_price, selected_ticket):
    data = Tickets()
    data.snapshot["document"]["party"]["value"] = {"size": 1, "breakdown": {"adult": 1}}
    data.visit("park", "qms")
    data.visit("show", "qms", parent="park", program_id="djmh")
    data.price("place", "qms", 8000)
    data.price("program", "djmh", 2000)
    data.ticket("djmh-pass", bundle_price, [("place", "qms"), ("program", "djmh")])

    assert solver_ticket_total(data, expected_tickets={"park": selected_ticket}) == plan_ticket_total(data) == 10000
