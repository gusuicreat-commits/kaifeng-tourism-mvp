from datetime import timedelta
from itertools import pairwise
from types import SimpleNamespace

import pytest

from bianliang.arrange.recommendations import Recommendations
from bianliang.jobs.errors import JobError
from bianliang.planning.costs import candidate_costs
from bianliang.planning.facts import Facts
from bianliang.planning.free_time import free_periods, suggestions
from bianliang.planning.input_adjustments import planned_start_anchor
from bianliang.planning.prepare import prepare
from bianliang.planning.presentation import candidate_days
from bianliang.planning.replan import validate_scope
from bianliang.planning.timing_notices import return_bound
from bianliang.planning.tradeoff_summary import pace_components
from bianliang.planning.transfers import FixtureTransferProvider, UnavailableTransferProvider, transfer_blocks_insertion
from tests.planning_helpers import DAY, at, document, lunch
from tests.test_arrange import group
from tests.test_multiday import overnight, solved, trip_document
from tests.test_weather_rules import Forecast, transfers


OPEN = {"state": "unlimited", "value": None, "strength": None}
NEXT_DAY = DAY + timedelta(days=1)


@pytest.fixture
def city():
    facts = {"place": {}, "catalog": {}, "opening_rule": {}, "evidence": {}, "source": {"fixture": {"revision": 1}}}
    for index, place in enumerate(("west", "east", "nearby", "start", "end")):
        facts["place"][place] = {"place_id": place, "name": place, "place_type": "museum", "suggested_stay_min": 30,
                                 "longitude": 114.30 + index * .001, "latitude": 34.8, "coordinate_system": "gcj02"}
        item = f"place:{place}"
        facts["catalog"][item] = {"item_id": item, "item_type": "place", "place_id": place, "title": place,
                                  "publish_status": "published"}
        for day in (DAY, NEXT_DAY):
            rule = f"{place}:{day}"
            facts["opening_rule"][rule] = {"place_id": place, "rule_id": rule, "business_date": str(day),
                                           "opens_at": at("08:00", day).isoformat(), "closes_at": at("20:00", day).isoformat()}
            facts["evidence"][rule] = {"object_type": "opening_rule", "object_id": rule, "source_id": "fixture",
                                       "field": "opening", "note": "test"}
    return facts


def shops(city, count=6):
    dish = "food_wb_000001"
    city["food"] = {dish: {"food_id": dish, "name": "灌汤包"}}
    city["catalog"][f"food:{dish}"] = {"item_id": f"food:{dish}", "item_type": "food", "food_id": dish,
                                       "title": "灌汤包", "publish_status": "published"}
    city["vendor"], city["supply"] = {}, {}
    for index in range(count):
        shop = f"shop{index}"
        city["place"][shop] = {**city["place"]["nearby"], "place_id": shop, "name": shop,
                               "place_type": "restaurant", "latitude": 34.86 - index * .01}
        city["opening_rule"][shop] = {**city["opening_rule"][f"nearby:{DAY}"], "place_id": shop, "rule_id": shop}
        city["vendor"][shop] = {"vendor_id": shop, "place_id": shop, "meal_periods": ["lunch"]}
        city["supply"][shop] = {"supply_id": shop, "food_id": dish, "vendor_id": shop}
        for kind in ("opening_rule", "supply"):
            city["evidence"][f"{kind}:{shop}"] = {**city["evidence"][f"nearby:{DAY}"], "object_type": kind, "object_id": shop}
    return city


def plan(city, doc, provider, **kwargs):
    entries = [{"item_id": item, "interest_group": "play", "priority": "must"} for item in ("place:west", "place:east")]
    snapshot = prepare("open-endpoints", entries, doc, ["play"], DAY, city, provider, **kwargs)
    return snapshot, candidate_days(snapshot, solved(snapshot).schedule)


@pytest.mark.parametrize(("open_start", "open_end"), [(True, True), (True, False), (False, True)])
def test_only_real_transfers_are_queried_counted_and_displayed(city, open_start, open_end):
    doc = document()
    if open_start:
        doc["start_point"] = OPEN
    if open_end:
        doc["end_point"] = OPEN
    provider = FixtureTransferProvider(default_minutes=7)
    prefetched = []
    provider.prefetch = lambda legs, day: prefetched.extend((a.loc_id, b.loc_id) for a, b, _ in legs)
    progress = []
    snapshot, (day,) = plan(city, doc, provider, report_routes=lambda *args: progress.append(args))
    queried = [(a, b) for a, b, _, _ in provider.calls]
    assert queried == prefetched and all(a.startswith("place:") and b.startswith("place:") for a, b in queried)
    assert progress == [(1, 1, done, len(queried)) for done in range(len(queried) + 1)]
    if open_start and open_end:
        assert set(queried) == {("place:west", "place:east"), ("place:east", "place:west")}
        real = {"place:west", "place:east"}
        virtual = ({("open:start_point", dest) for dest in real | {"open:end_point"}}
                   | {(origin, "open:end_point") for origin in real})
        assert {(leg["from_loc"], leg["to_loc"]) for leg in snapshot["transfers"]} == set(queried) | virtual
    assert (day["start"] is None) == open_start and (day["end"] is None) == open_end
    stops = day["activities"]
    assert {row["item_id"] for row in stops} == {"place:west", "place:east"}
    assert stops[0]["start"] == 540 + (0 if open_start else 7)
    route = [row["activity_id"] for row in stops]
    if not open_start:
        route.insert(0, None)
    if not open_end:
        route.append(None)
    assert [(leg["from_activity_id"], leg["to_activity_id"]) for leg in day["transfers"]] == list(pairwise(route))
    assert all(leg["estimate"]["minutes"] == 7 for leg in day["transfers"])
    assert len([cost for cost in candidate_costs(snapshot, [day])["items"] if "transfer" in cost]) == len(route) - 1
    open_legs = [leg for leg in snapshot["transfers"] if leg["mode"] == "open_endpoint"]
    assert open_legs and all(leg["minutes"] == leg["walking_m"] == leg["known_cost_minor"] == 0 for leg in open_legs)
    assert pace_components({str(DAY): snapshot["days"][0]}, [day]) is not None


def test_open_start_waits_for_opening_and_free_time_uses_real_anchors(city):
    city["opening_rule"][f"west:{DAY}"].update(opens_at=at("11:00").isoformat(), closes_at=at("11:30").isoformat())
    city["opening_rule"][f"east:{DAY}"]["opens_at"] = at("14:00").isoformat()
    doc = document(start_point=OPEN, end_point=OPEN)
    snapshot, (day,) = plan(city, doc, FixtureTransferProvider(default_minutes=7))
    assert day["activities"][0]["start"] == 660
    # 末站后的原地休息（候选里会带上一站的位置）也不算空档
    last_place = day["activities"][-1]["place"]
    day["activities"].append({"activity_id": "rest", "kind": "rest", "place": last_place, "start": 1020, "end": 1050})
    assert [(start, end) for start, end, *_ in free_periods(day, snapshot["days"][0])] == [(690, 840 - 7)]
    periods = suggestions(day, snapshot["days"][0], Facts(city), doc, {"place:start", "place:end"})
    assert [(p["start"], p["end"]) for p in periods] == [(690, 840 - 7)]
    assert any(item["item_id"] == "place:nearby" and item["anchor"] in ("east", "west") for item in periods[0]["items"])


def test_recommendation_fits_without_inbound_margin_or_return_trip(city):
    # 两次各 30 分钟的游览，中间 7 分钟步行和 10 分钟卡片缓冲，刚好在 10:17 结束。
    doc = document(start_point=OPEN, end_point=OPEN, day_windows={"default": {"start": "09:00", "end": "10:17"}, "overrides": {}})
    starter = group("pair", "2h", ["place:west", "place:east"])
    routes = FixtureTransferProvider(default_minutes=7)
    recommender = Recommendations([starter], doc, DAY, city, routes, set(), [])
    offer, reason = recommender.offer(starter, starter.items)
    assert reason is None and offer["finish_by"] == "10:17"
    assert [call[:2] for call in routes.calls] == [("place:west", "place:east")]


def test_open_ends_on_two_days_connect_through_lodging(city):
    doc = trip_document(start_point=OPEN, end_point=OPEN, day_assignments={"place:west": str(DAY), "place:east": str(NEXT_DAY)})
    _, (first, last) = plan(city, doc, FixtureTransferProvider(default_minutes=7), lodging={"overnights": [overnight()]})
    assert first["start"] is last["end"] is None
    assert first["end"] == last["start"] and first["end"]["place_id"] == "start"
    (outbound,), (inbound,) = first["transfers"], last["transfers"]
    assert outbound["from_activity_id"] == first["activities"][0]["activity_id"] and outbound["to_activity_id"] is None
    assert inbound["to_activity_id"] == last["activities"][0]["activity_id"] and inbound["from_activity_id"] is None


@pytest.mark.parametrize("open_start", [True, False])
def test_relaxed_free_first_day_with_open_start_needs_no_rest(city, open_start):
    # 首日留作自由活动、自行用餐：起点不固定时这天没有地方歇，不排默认休息；固定起点照旧在出发点歇
    doc = trip_document(end_point=OPEN, pace="relaxed", free_days=[str(DAY)], meal_authorizations=OPEN,
                        day_assignments={"place:west": str(NEXT_DAY), "place:east": str(NEXT_DAY)})
    if open_start:
        doc["start_point"] = OPEN
    snapshot, (first, last) = plan(city, doc, FixtureTransferProvider(default_minutes=7), lodging={"overnights": [overnight()]})
    assert [row["kind"] for row in first["activities"]] == ([] if open_start else ["rest"])
    detail, = [row["detail"] for row in snapshot["assumptions"] if row["code"] == "default_rest"]
    assert ("不排默认休息" in detail) == open_start
    assert sum(row["end"] - row["start"] for row in last["activities"] if row["kind"] == "rest") == 60


def test_system_lunch_between_open_endpoints(city):
    doc = document(start_point=OPEN, end_point=OPEN, meal_authorizations=lunch())
    _, (day,) = plan(shops(city), doc, FixtureTransferProvider(default_minutes=7))
    meal, = [row for row in day["activities"] if row["kind"] == "meal"]
    assert meal["origin"] == "system" and meal["satisfies_meals"] == [f"meal:{DAY}:lunch"]


def test_open_endpoints_prune_vendors_by_the_basket_place(city):
    entries = [{"item_id": "place:west", "interest_group": "play", "priority": "must"},
               {"item_id": "food:food_wb_000001", "interest_group": "eat", "priority": "must"}]
    snapshot = prepare("shops", entries, document(start_point=OPEN, end_point=OPEN), ["play", "eat"], DAY,
                       shops(city), FixtureTransferProvider(default_minutes=7))
    assert {row["dining"]["vendor_id"] for row in snapshot["activities"] if row["kind"] == "food"} == {
        "shop1", "shop2", "shop3", "shop4", "shop5"}
    solved(snapshot)


def test_rain_uses_a_real_location_and_only_prices_the_intermediate_taxi(city):
    class LocalRain(Forecast):
        def qweather_daily(self, lon, lat, day):
            assert (lon, lat) in [(row["longitude"], row["latitude"]) for row in city["place"].values()]
            return super().qweather_daily(lon, lat, day)

    quote = transfers().estimates["place:start", "place:park"]
    provider = FixtureTransferProvider({("place:west", "place:east"): quote, ("place:east", "place:west"): quote})
    doc = document(start_point=OPEN, end_point=OPEN, transport_modes=["walk", "taxi"])
    snapshot, (day,) = plan(city, doc, provider, weather=LocalRain(text_day="小雨"))
    leg, = day["transfers"]
    assert leg["estimate"]["mode"] == "taxi" and leg["estimate"]["known_cost_minor"] == 1500
    fare, = [row for row in candidate_costs(snapshot, [day])["items"] if row["category"] == "local_transport"]
    assert fare["amount_minor"] == 1500


@pytest.mark.parametrize("new_end", [OPEN, {"label": "车站", "place_id": "end", "coordinate_system": "unknown"}])
def test_replan_uses_updated_end_and_anchor(city, new_end):
    original = document(start_point=OPEN, end_point=OPEN) if new_end != OPEN else document()
    routes = FixtureTransferProvider(default_minutes=7)
    frozen, days = plan(city, original, routes)
    scope = {"dates": [str(DAY)], "anchor": {"time": "13:00", "label": "当前位置", "place_id": "start"}}
    base = {"days": days, "costs": candidate_costs(frozen, days)}
    context = {"base": base, "base_document": original, "base_preparation": frozen, "states": {}, "scope": scope}
    _, (day,) = plan(city, document(start_point=original["start_point"], end_point=new_end), routes, replan=context)
    assert day["start"]["place_id"] == "start" and day["activities"][0]["start"] == 13 * 60 + 7
    assert (day["end"] is None) == (new_end == OPEN)
    assert (day["transfers"][-1]["to_activity_id"] is not None) == (new_end == OPEN)


def test_before_departure_replan_adds_a_visit_from_original_start_time(city):
    doc = document(start_point=OPEN, end_point=OPEN)
    routes = FixtureTransferProvider(default_minutes=7)
    frozen, days = plan(city, doc, routes)
    assert planned_start_anchor(doc, SimpleNamespace(content={"days": days}), at("08:15")) is None
    # 出发前把起点改成具体地点：按新起点和出发时刻重排，不再追问位置
    station = {"place_id": "start", "label": "起点", "coordinate_system": "gcj02"}
    moved = document(start_point={"state": "value", "value": station, "strength": None}, end_point=OPEN)
    assert planned_start_anchor(moved, SimpleNamespace(content={"days": days}), at("08:15")) == {**station, "time": "09:00"}
    assert planned_start_anchor(moved, SimpleNamespace(content={"days": days}), at("09:01")) is None
    scope = validate_scope({"dates": [str(DAY)], "input_changes": True}, doc, lifecycle="confirmed", now=at("08:15"))
    assert "anchor" not in scope
    context = {"base": {"days": days, "costs": candidate_costs(frozen, days)}, "base_document": doc,
               "base_preparation": frozen, "states": {}, "scope": scope}
    entries = [*frozen["entries"], {"item_id": "place:nearby", "interest_group": "play", "priority": "want"}]
    updated = prepare("added-visit", entries, doc, ["play"], DAY, city, routes, replan=context)
    day, = candidate_days(updated, solved(updated).schedule)
    assert {row["item_id"] for row in day["activities"]} == {"place:west", "place:east", "place:nearby"}
    assert day["start"] is None and day["activities"][0]["start"] == 9 * 60
    assert all(leg["from_activity_id"] is not None for leg in day["transfers"])


@pytest.mark.parametrize(("lifecycle", "clock"), [("in_progress", "08:15"), ("confirmed", "09:01")])
def test_started_trip_or_elapsed_departure_requires_current_location(lifecycle, clock):
    with pytest.raises(JobError, match="anchor_required"):
        validate_scope({"dates": [str(DAY)], "input_changes": True}, document(start_point=OPEN),
                       lifecycle=lifecycle, now=at(clock))


@pytest.mark.parametrize("open_start", [True, False])
def test_relaxed_midday_rest_needs_a_real_stop(city, open_start):
    # 首站 13 点才开门。固定起点可先歇一小时，开放起点只能在到达实际景点之后歇。
    for place in ("west", "east"):
        city["opening_rule"][f"{place}:{DAY}"]["opens_at"] = at("13:00").isoformat()
    doc = document(pace="relaxed", day_windows={"default": {"start": "12:00", "end": "18:00"}, "overrides": {}},
                   end_point=OPEN)
    if open_start:
        doc["start_point"] = OPEN
    _, (day,) = plan(city, doc, FixtureTransferProvider(default_minutes=0))
    first_visit = next(row for row in day["activities"] if row["kind"] != "rest")
    rests = [row for row in day["activities"] if row["kind"] == "rest"]
    assert sum(row["end"] - row["start"] for row in rests) == 60
    if open_start:
        assert all(row["start"] >= first_visit["end"] for row in rests)
    else:
        assert [(row["start"], row["end"]) for row in rests] == [(720, 780)]


def test_dish_only_basket_and_system_meal_rank_shops_from_gulou(city):
    shops(city, count=8)
    # 鼓楼两侧的店按实距排序为 7、6、5、4、3、2、1、0，和编号顺序相反。
    for index, offset in enumerate([.08, -.07, .06, -.05, .04, -.03, .02, -.01]):
        city["place"][f"shop{index}"].update(longitude=114.3536 + offset, latitude=34.7925)
    doc = document(start_point=OPEN, end_point=OPEN, meal_authorizations=lunch())
    entries = [{"item_id": "food:food_wb_000001", "interest_group": "eat", "priority": "must"}]
    snapshot = prepare("gulou", entries, doc, ["eat"], DAY, city, FixtureTransferProvider(default_minutes=7))
    options = snapshot["activities"]
    assert {row["dining"]["vendor_id"] for row in options if row["kind"] == "food"} == {
        "shop7", "shop6", "shop5", "shop4", "shop3"}
    # 补饭先留每道菜最近两家，再按原规则补足六家不同店。
    assert {row["dining"]["vendor_id"] for row in options if row["kind"] == "meal"} == {
        "shop7", "shop6", "shop5", "shop4", "shop3", "shop2"}
    assert snapshot["days"][0]["start"]["lon"] is snapshot["days"][0]["end"]["lon"] is None


@pytest.mark.parametrize("fixed_edge", ["start_point", "end_point"])
def test_fixed_endpoint_that_is_also_a_visit_keeps_its_interstop_legs(city, fixed_edge):
    fixed = {"place_id": "west", "label": "west"}
    doc = document(start_point=fixed if fixed_edge == "start_point" else OPEN, end_point=fixed if fixed_edge == "end_point" else OPEN)
    first, last = ("east", "west") if fixed_edge == "start_point" else ("west", "east")
    city["opening_rule"][f"{first}:{DAY}"]["closes_at"] = at("09:45").isoformat()
    city["opening_rule"][f"{last}:{DAY}"]["opens_at"] = at("11:00").isoformat()
    _, (day,) = plan(city, doc, FixtureTransferProvider(default_minutes=7))
    assert [row["item_id"] for row in day["activities"]] == [f"place:{first}", f"place:{last}"]
    assert len(day["transfers"]) == 2


@pytest.mark.parametrize("open_end", [True, False])
def test_timing_notice_return_bound_includes_only_real_travel(city, open_end):
    doc = document(start_point=OPEN)
    if open_end:
        doc["end_point"] = OPEN
    snapshot, _ = plan(city, doc, FixtureTransferProvider(default_minutes=7))
    day, = snapshot["days"]
    option = next(row for row in snapshot["activities"] if row["item_id"] == "place:west")
    assert return_bound(snapshot, day, [option], {}, 900, 920) == 930 + (0 if open_end else 7)


def test_a_shop_without_coordinates_is_not_planned_between_open_endpoints(city):
    # 起终点都不固定也不查路，但唯一的店没有坐标、没法导航：和以前一样算缺资料，不排进行程
    shops(city, count=1)
    city["place"]["shop0"].update(longitude=None, latitude=None)
    doc = document(start_point=OPEN, end_point=OPEN, meal_authorizations=OPEN)
    entries = [{"item_id": "food:food_wb_000001", "interest_group": "eat", "priority": "must"}]
    snapshot = prepare("no-coordinates", entries, doc, ["eat"], DAY, city, UnavailableTransferProvider())
    assert {gap["reason"] for gap in snapshot["gaps"] if gap["field"] == "transfer"} == {"coordinate_unavailable"}
    assert snapshot["business_result"] == "need_facts"


@pytest.mark.parametrize(("priority", "requirement"), [("must", "blocking"), ("want", "advisory")])
def test_open_endpoints_classify_only_interstop_transfer_gaps(city, priority, requirement):
    doc = document(start_point=OPEN, end_point=OPEN)
    entries = [{"item_id": "place:west", "interest_group": "play", "priority": "must"},
               {"item_id": "place:east", "interest_group": "play", "priority": priority}]
    snapshot = prepare("missing-legs", entries, doc, ["play"], DAY, city, FixtureTransferProvider())
    assert {(gap["from_loc"], gap["to_loc"], gap["requirement"]) for gap in snapshot["gaps"] if gap["field"] == "transfer"} == {
        ("place:west", "place:east", requirement), ("place:east", "place:west", requirement)}
    if priority == "must":
        assert snapshot["business_result"] == "need_facts"
    else:
        result = solved(snapshot)
        assert transfer_blocks_insertion(snapshot, result.schedule, "place:east")
