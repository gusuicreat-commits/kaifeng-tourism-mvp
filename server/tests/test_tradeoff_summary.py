from copy import deepcopy

import pytest

from bianliang.planning.costs import summarize
from bianliang.planning.tradeoff_summary import compare_plans


DATE = "2026-11-25"
NEXT_DATE = "2026-11-26"
LAST_DATE = "2026-11-27"
HOME, HOTEL = {"loc_id": "home"}, {"loc_id": "hotel"}


def _snapshot(*dates):
    days = [{"date": date, "window_start": 540, "window_end": 1200, "start": HOME, "end": HOTEL} for date in dates]
    return {"planner_input": {"day": days[0], "days": days if len(dates) > 1 else []}}


def _row(identity, kind, start, end, location=None, **extra):
    return {"activity_id": identity, "kind": kind, "start": start, "end": end, "loc_id": location, **extra}


def _leg(left, right, source, target, minutes):
    return {"from_activity_id": left, "to_activity_id": right,
            "estimate": {"from_loc": source, "to_loc": target, "minutes": minutes, "mode": "taxi"}}


def _day(*, date=DATE, start_gap=10, visit=60, rest=30, meal=60, back=15):
    arrival = 540 + start_gap
    rest_start = arrival + visit + 20
    lunch_start = rest_start + rest + 10
    return {
        "date": date, "start": HOME, "end": HOTEL,
        "activities": [_row("visit", "visit", arrival, arrival + visit, "museum"),
                       _row("rest", "rest", rest_start, rest_start + rest),
                       _row("lunch", "meal", lunch_start, lunch_start + meal, "lunch")],
        "transfers": [_leg(None, "visit", "home", "museum", 10),
                      _leg("visit", "lunch", "museum", "lunch", 5),
                      _leg("lunch", None, "lunch", "hotel", back)],
    }


def _cost(amount, *unknown):
    return summarize([{"category": "local_transport", "amount_minor": amount, "known": True}, *unknown])


def _unknown(category, **subject):
    return {"date": DATE, "category": category, "amount_minor": None, "known": False, **subject}


def test_reports_observed_time_difference_in_both_directions():
    default = _day()
    money = _day(start_gap=20, visit=85, rest=60, meal=45, back=35)
    assert compare_plans(_snapshot(DATE), [default], _cost(15000), [money], _cost(3100)) == (
        "另有一个安排：已知费用少约 119 元，路上和等候合计多约 20 分钟。",
        "另有一个安排：路上和等候合计少约 20 分钟，已知费用多约 119 元。",
    )


@pytest.mark.parametrize(("saving", "extra", "offered"), [
    (1999, 10, False), (2000, 9, True), (2000, 3, True), (2000, 10, True), (2000, -10, True), (-2000, 10, False),
])
def test_only_the_saving_threshold_decides_whether_to_offer(saving, extra, offered):
    result = compare_plans(_snapshot(DATE), [_day(back=30)], _cost(8000),
                           [_day(back=30 + extra)], _cost(8000 - saving))
    assert (result is not None) is offered


def test_compares_all_days_in_the_frozen_scope():
    default = [_day(), _day(date=NEXT_DATE)]
    money = [_day(back=21), _day(date=NEXT_DATE, start_gap=15)]
    result = compare_plans(_snapshot(DATE, NEXT_DATE), default, _cost(15000), money, _cost(3100))
    assert result and "合计多约 6 分钟" in result[0]
    assert compare_plans(_snapshot(DATE, NEXT_DATE), default, _cost(15000), money[:1], _cost(3100)) is None


@pytest.mark.parametrize("omitted", [False, True])
def test_missing_transfer_estimates_are_not_implied_by_schedule_gaps(omitted):
    money = _day(start_gap=70)
    if omitted:
        money["transfers"].pop()
    else:
        money["transfers"][0]["estimate"] = None
    assert compare_plans(_snapshot(DATE), [_day()], _cost(15000), [money], _cost(3100)) is None


def test_park_waiting_does_not_include_free_tour_or_projects():
    default = {
        "date": DATE, "start": HOME, "end": HOTEL,
        "activities": [
            _row("park", "park_visit", 540, 705, "home", park_base_min=45, park_empty_min=90),
            _row("show", "session", 585, 615, "park", parent_activity_id="park"),
            _row("meal", "meal", 630, 660, "park", parent_activity_id="park"),
        ],
        "transfers": [_leg("park", None, "home", "hotel", 15)],
    }
    money = deepcopy(default)
    money["activities"][0]["end"] += 30
    money["activities"][2].update(start=660, end=690)
    result = compare_plans(_snapshot(DATE), [default], _cost(15000), [money], _cost(3100))
    assert result and "合计多约 30 分钟" in result[0]

    # The default park stay can be shortened without losing time waiting or in transit.
    default["activities"][0]["end"] -= 15
    result = compare_plans(_snapshot(DATE), [default], _cost(15000), [money], _cost(3100))
    assert result and "合计多约 30 分钟" in result[0]


def test_unchanged_unknown_expenses_allow_a_known_cost_comparison_with_a_notice():
    unknown = _unknown("tickets", activity_id="visit")
    result = compare_plans(_snapshot(DATE), [_day()], _cost(15000, unknown),
                           [_day(back=45)], _cost(3100, unknown))
    assert result and all(text.endswith("部分价格未知。") for text in result)


@pytest.mark.parametrize(("category", "activity_id", "quantity", "include_old"), [
    ("tickets", "visit", 1, True),
    ("tickets", "visit", 2, False),
    ("food", "lunch", 1, False),
    ("tickets", "new-visit", 1, False),
])
def test_new_unknown_expenses_do_not_count_as_savings(category, activity_id, quantity, include_old):
    old = _unknown("tickets", activity_id="visit", quantity=1)
    new = _unknown(category, activity_id=activity_id, quantity=quantity)
    unknown = [old, new] if include_old else [new]
    assert compare_plans(_snapshot(DATE), [_day()], _cost(15000, old),
                         [_day(back=45)], _cost(3100, *unknown)) is None


def test_unchanged_cost_index_cannot_hide_a_new_unknown_transport_mode():
    unknown = _unknown("local_transport", transfer=f"{DATE}:2")
    money = _day(back=45)
    money["transfers"][-1]["estimate"]["mode"] = "transit"
    assert compare_plans(_snapshot(DATE), [_day()], _cost(15000, unknown),
                         [money], _cost(3100, unknown)) is None


@pytest.mark.parametrize("change", [None, "dish", "vendor", "quantity", "reason"])
def test_same_unknown_dish_can_move_dates_but_a_different_expense_cannot(change):
    default = [_day(date=day) for day in (DATE, NEXT_DATE, LAST_DATE)]
    money = [_day(date=day, back=58 if day == LAST_DATE else 15) for day in (DATE, NEXT_DATE, LAST_DATE)]

    def mark_dish(day, *, vendor, dish, quantity, reason):
        date = day["date"]
        identity = f"system:meal:{date}:lunch:{vendor}:opening:{date}:{dish}"
        row = day["activities"][-1]
        row.update(activity_id=identity, dining={"vendor_id": vendor, "dish_id": dish})
        day["transfers"][-2]["to_activity_id"] = identity
        day["transfers"][-1]["from_activity_id"] = identity
        return _unknown("food", activity_id=identity, date=date, unit="person", quantity=quantity, reason=reason)

    old = mark_dish(default[-1], vendor="steak-house", dish="爆汁嫩牛肉", quantity=2, reason="price_rules_missing")
    new = mark_dish(money[0], vendor="another-store" if change == "vendor" else "steak-house",
                    dish="炸鸡" if change == "dish" else "爆汁嫩牛肉", quantity=3 if change == "quantity" else 2,
                    reason="audience_price_missing" if change == "reason" else "price_rules_missing")
    result = compare_plans(_snapshot(DATE, NEXT_DATE, LAST_DATE), default, _cost(32900, old), money, _cost(12000, new))
    if change is None:
        assert result == (
            "另有一个安排：已知费用少约 209 元，路上和等候合计多约 43 分钟。部分价格未知。",
            "另有一个安排：路上和等候合计少约 43 分钟，已知费用多约 209 元。部分价格未知。",
        )
    else:
        assert result is None


@pytest.mark.parametrize("change", [None, "place", "ticket"])
def test_unknown_ticket_matches_across_dates_only_for_the_same_place_and_product(change):
    snapshot = _snapshot(DATE, NEXT_DATE)
    default = [_day(), _day(date=NEXT_DATE)]
    money = [_day(back=45), _day(date=NEXT_DATE)]

    def mark_ticket(day, *, place, ticket):
        date = day["date"]
        identity = f"visit:place:{place}:rule:{date}"
        day["activities"][0]["activity_id"] = identity
        day["transfers"][0]["to_activity_id"] = identity
        day["transfers"][1]["from_activity_id"] = identity
        snapshot.setdefault("activity_details", {})[identity] = {"place_id": place}
        return _unknown("tickets", activity_id=identity, ticket_product_id=ticket, date=date)

    old = mark_ticket(default[1], place="museum", ticket="standard")
    new = mark_ticket(money[0], place="new-museum" if change == "place" else "museum",
                      ticket="premium" if change == "ticket" else "standard")
    result = compare_plans(snapshot, default, _cost(15000, old), money, _cost(3100, new))
    assert (result is not None) is (change is None)


@pytest.mark.parametrize("category", ["local_transport", "lodging"])
def test_unknown_transport_and_lodging_on_another_date_are_not_equivalent(category):
    def expense(date):
        return _unknown(category, **({"transfer": f"{date}:2"} if category == "local_transport" else {"night": date}),
                        date=date)

    default = [_day(), _day(date=NEXT_DATE), _day(date=LAST_DATE)]
    money = [_day(back=45), _day(date=NEXT_DATE), _day(date=LAST_DATE)]
    assert compare_plans(_snapshot(DATE, NEXT_DATE, LAST_DATE), default, _cost(15000, expense(DATE)),
                         money, _cost(3100, expense(NEXT_DATE))) is None


def test_departure_gap_before_the_first_stop_is_not_waiting():
    # Leaving 60 minutes later with the same 10-minute ride is not extra time on the road.
    result = compare_plans(_snapshot(DATE), [_day()], _cost(15000), [_day(start_gap=70)], _cost(3100))
    assert result[0] == "另有一个安排：已知费用少约 119 元，路上和等候时间差不多。"


def test_a_small_time_difference_is_still_offered_and_stated_plainly():
    result = compare_plans(_snapshot(DATE), [_day()], _cost(15000), [_day(back=12)], _cost(5000))
    assert result == ("另有一个安排：已知费用少约 100 元，路上和等候时间差不多。",
                      "另有一个安排：路上和等候时间差不多，已知费用多约 100 元。")
    faster = compare_plans(_snapshot(DATE), [_day()], _cost(15000), [_day(back=5)], _cost(5000))
    assert faster[0] == "另有一个安排：已知费用少约 100 元，路上和等候合计少约 10 分钟。"


def test_extra_walking_is_named_when_known():
    default, money = _day(), _day(back=20)
    money["transfers"][-1]["estimate"].update(mode="walk", walking_m=1240)
    result = compare_plans(_snapshot(DATE), [default], _cost(15000), [money], _cost(3100))
    assert result == ("另有一个安排：已知费用少约 119 元，路上和等候合计多约 5 分钟，多走约 1200 米。",
                      "另有一个安排：路上和等候合计少约 5 分钟，少走约 1200 米，已知费用多约 119 元。")


def test_a_different_shop_is_named_when_time_and_walking_do_not_explain_the_saving():
    money = _day()
    money["activities"][-1]["activity_id"] = "lunch-elsewhere"
    money["transfers"][-2]["to_activity_id"] = money["transfers"][-1]["from_activity_id"] = "lunch-elsewhere"
    result = compare_plans(_snapshot(DATE), [_day()], _cost(15000), [money], _cost(3100))
    assert result[0] == "另有一个安排：已知费用少约 119 元，路上和等候时间差不多，部分饭店换成了别家。"
