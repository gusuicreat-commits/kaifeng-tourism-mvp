from datetime import date, timedelta
from types import SimpleNamespace

from ortools.sat.python import cp_model

from bianliang.planner.contract import CostRules
from bianliang.planner.scoring import known_cost
from bianliang.planning.costs import activity_costs, planner_costs
from tests.test_ticket_windows import Tickets


def solver_ticket_total(data):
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
        cp.add(present == 1)
        intervals[identity] = SimpleNamespace(present=present, start=cp.new_constant(start),
                                              end=cp.new_constant(start + duration))
    problem = SimpleNamespace(activities=[SimpleNamespace(**row) for row in data.rows],
                              day=SimpleNamespace(date=trip_start), cost_rules=rules)
    cost = known_cost(SimpleNamespace(cp=cp, problem=problem, intervals=intervals, object_dates=dates))
    cp.minimize(cost)
    solver = cp_model.CpSolver()
    assert solver.solve(cp) == cp_model.OPTIMAL
    return solver.value(cost)


def plan_ticket_total(data):
    return sum(row["amount_minor"] for row in activity_costs(data.snapshot, data.rows)
               if row["category"] == "tickets" and row["known"])


def test_direct_city_wall_price():
    data = Tickets()
    data.visit("wall", "wall")
    data.price("place", "wall", 4000)

    assert solver_ticket_total(data) == plan_ticket_total(data) == 8000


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


def test_multiday_pass_covers_two_days_in_same_solver_window():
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


def test_multiday_pass_differs_when_trip_aligned_window_splits_first_use_window():
    data = Tickets()
    data.visit("third", "qms", 2)
    data.visit("fourth", "qms", 3)
    data.ticket("pass", 10000, [("place", "qms")], 3)

    assert (solver_ticket_total(data), plan_ticket_total(data)) == (40000, 20000)


def test_activated_pass_differs_after_sales_end_inside_validity_window():
    data = Tickets()
    data.visit("first", "qms")
    data.visit("second", "qms", 1)
    data.price("place", "qms", 12000)
    data.ticket("pass", 10000, [("place", "qms")], 3,
                effective_to=f"{data.rows[1]['date']}T00:00:00+08:00")

    assert (solver_ticket_total(data), plan_ticket_total(data)) == (44000, 20000)


def test_park_and_show_cost_differs_when_solver_prioritizes_child_coverage():
    data = Tickets()
    data.visit("park", "qms")
    data.visit("show", "qms", parent="park", program_id="djmh")
    data.price("place", "qms", 8000)
    data.price("program", "djmh", 2000)
    data.ticket("djmh-pass", 15000, [("place", "qms"), ("program", "djmh")])

    assert (solver_ticket_total(data), plan_ticket_total(data)) == (30000, 20000)
