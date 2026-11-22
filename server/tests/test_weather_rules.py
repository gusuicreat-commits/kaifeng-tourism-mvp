from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from bianliang.itinerary.confirmation import confirm
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.worker import Worker
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.costs import candidate_costs
from bianliang.planning.handler import make_handler
from bianliang.planning.presentation import candidate_days
from bianliang.planning.transfers import Estimate, FixtureTransferProvider
from bianliang.planning.weather_rules import candidate_assumptions, classify_weather
from bianliang.providers.schemas import ProviderResult
from tests.itinerary_helpers import OWNER_REF, frozen_body
from tests.planning_helpers import DAY, document, enqueue
from tests.test_multiday import overnight, solved, trip_document, trip_prepared
from tests.test_planning_jobs import candidate


@pytest.mark.parametrize("status,data,kind,hot", [
    ("ok", {"text_day": "小雨"}, "rain", False),
    ("ok", {"text_day": "雷阵雨", "temp_max": "36"}, "rain", True),
    ("ok", {"text_day": "晴", "temp_max": 36}, "hot", True),
    ("ok", {"text_day": "晴", "temp_max": 34}, "normal", False),
    ("ok", {"text_day": "暴雨", "temp_max": 35}, "severe", True),
    ("ok", {"wind_scale_day": "5-6"}, "severe", False),
    ("ok", {"wind_scale_day": "3-4"}, "normal", False),
    ("ok", {"text_day": "晴", "precip": "1.2"}, "rain", False),
    ("ok", {"text_day": "雨夹雪", "temp_max": ""}, "rain", False),
    ("error", {"text_day": "雷暴", "temp_max": "36"}, "unavailable", False),
    ("out_of_range", None, "unavailable", False),
])
def test_classification(status, data, kind, hot):
    rule = classify_weather({"status": status, "data": data})
    assert (rule.kind, rule.hot) == (kind, hot)


class Forecast:
    def __init__(self, status="ok", **data):
        self.status, self.data = status, data
        self.dates = []

    def coordinate_gap(self, point, day):
        return self.qweather_daily(None, None, day)

    def qweather_daily(self, lon, lat, day):
        self.dates.append(day)
        return ProviderResult(provider="qweather", capability="weather_daily", params={"date": str(day)},
                              status=self.status, data=self.data if self.status == "ok" else None,
                              fetched_at=datetime.now(UTC), valid_until=None, source={"name": "fixture", "endpoint_path": "/fixture"},
                              error=None, from_cache=False, snapshot_id=uuid4())


def transfers(walk_distance=900):
    taxi_cost = {"known": True, "amount_minor": 1500, "unit": "vehicle"}
    modes = {"walk": {"minutes": 12, "distance_m": walk_distance, "source_ref": "walk-snapshot"},
             "taxi": {"minutes": 13, "distance_m": 1000, "source_ref": "taxi-snapshot", "cost": taxi_cost}}
    pairs = {("place:start", "place:park"): Estimate(12, "walk", {"snapshot_id": "walk-snapshot", "modes": modes}),
             ("place:park", "place:end"): Estimate(8, "walk", {"distance_m": 600})}
    return FixtureTransferProvider(pairs, default_minutes=5)


@pytest.mark.parametrize("modes,distance,status,expected", [
    (["walk", "taxi"], 900, "ok", "taxi"),
    (["walk", "taxi"], 800, "ok", "taxi"),
    (["walk", "taxi"], 600, "ok", "taxi"),
    (["walk", "taxi"], 500, "ok", "taxi"),
    (["walk", "taxi"], 499, "ok", "walk"),
    (["walk", "taxi"], None, "ok", "walk"),
    (["walk"], 900, "ok", "walk"),
    (["walk", "taxi"], 900, "out_of_range", "walk"),
])
def test_rain_reuses_taxi_estimate_before_costing(db_session, planning_catalog, modes, distance, status, expected):
    doc = document(transport_modes=modes)
    provider = transfers(distance)
    snapshot = trip_prepared(db_session, [("place:park", "must")], doc, provider=provider,
                             weather=Forecast(status, text_day="小雨"))
    result = solved(snapshot)
    days = candidate_days(snapshot, result.schedule)
    assert len(provider.calls) == len({(first, last, day) for first, last, _, day in provider.calls})
    long_leg, short_leg = [row["estimate"] for row in days[0]["transfers"]]
    assert (short_leg["mode"], short_leg["minutes"], short_leg["walking_m"]) == ("walk", 8, 600)
    assert long_leg["mode"] == expected
    if expected == "taxi":
        assert (long_leg["minutes"], long_leg["walking_m"], long_leg["source_ref"]["snapshot_id"],
                long_leg["known_cost_minor"]) == (18, 0, "taxi-snapshot", 1500)
        assert long_leg["source_ref"]["taxi_wait_min"] == 5
        assert days[0]["activities"][0]["start"] >= 9 * 60 + 18
        fare = next(row for row in candidate_costs(snapshot, days)["items"] if row.get("transfer") == f"{DAY}:0")
        assert (fare["amount_minor"], fare["unit"], fare["quantity"]) == (1500, "vehicle", 1)
    else:
        assert (long_leg["minutes"], long_leg["walking_m"], long_leg["source_ref"]["snapshot_id"]) == (12, distance, "walk-snapshot")
    if status == "ok":
        assert snapshot["planner_input"]["reduce_walking_dates"] == [str(DAY)]
        detail = next(row["detail"] for row in snapshot["assumptions"] if row["code"] == "weather_rain")
        assert ("500 米以上的步行段改为打车" in detail) is (expected == "taxi")
        if modes == ["walk"]:
            assert "你只选了步行" in detail
    else:
        offline = trip_prepared(db_session, [("place:park", "must")], doc, provider=transfers(distance))
        assert snapshot["transfers"] == offline["transfers"] and snapshot["rests"] == offline["rests"]
        assert snapshot["planner_input"]["reduce_walking_dates"] == []
        assert next(row["detail"] for row in snapshot["assumptions"] if row["code"] == "weather_unavailable") == (
            "出发前 7 天内才有预报，临近出发时可重新生成方案。")


@pytest.mark.parametrize("pace,rest", [("balanced", None), ("relaxed", None), ("balanced", {"needed": False, "windows": []})])
def test_hot_rest_uses_midday_and_respects_user_setting(db_session, planning_catalog, pace, rest):
    fields = {"rest": rest} if rest is not None else {}
    snapshot = trip_prepared(db_session, [("place:park", "must")], document(pace=pace, **fields),
                             weather=Forecast(text_day="雷阵雨", temp_max="36"))
    days = candidate_days(snapshot, solved(snapshot).schedule)
    rests = [row for row in days[0]["activities"] if row["kind"] == "rest"]
    assert sum(row["end"] - row["start"] for row in rests) == (0 if rest is not None else 60)
    assert all(720 <= row["start"] < row["end"] <= 900 for row in rests)
    if pace == "relaxed":
        assert all(row["default"] and row["preferred_window"] == [720, 900] for row in snapshot["rests"])
    notes = [row for row in candidate_assumptions(snapshot, days) if row["code"] == "weather_rain"]
    assert len(notes) == 1 and "最高 36℃" in notes[0]["detail"]
    assert ("午间休息" in notes[0]["detail"]) == (rest is None)


def test_hot_rest_yields_to_wanted_activity_and_explains_omission(db_session, planning_catalog):
    doc = document(day_windows={"default": {"start": "12:00", "end": "14:40"}},
                   visit_durations={"place:park": {"minutes": 60}, "place:otherpark": {"minutes": 60}})
    snapshot = trip_prepared(db_session, [("place:park", "must"), ("place:otherpark", "want", 1)], doc,
                             weather=Forecast(text_day="晴", temp_max=36))
    days = candidate_days(snapshot, solved(snapshot).schedule)
    assert {row["item_id"] for row in days[0]["activities"]} == {"place:park", "place:otherpark"}
    assert "高温日未能安排午间休息" in next(row["detail"] for row in candidate_assumptions(snapshot, days)
                                          if row["code"] == "weather_hot")


def test_rain_does_not_replace_hard_walking_limit(db_session, planning_catalog):
    doc = document(walking_limit={"state": "value", "strength": "hard", "value": {"max_km": 1}})
    snapshot = trip_prepared(db_session, [("place:park", "must")], doc, provider=transfers(),
                             weather=Forecast(text_day="小雨"))
    request = PlannerInput.model_validate(snapshot["planner_input"])
    assert request.walking_hard and request.walking_limit_m == 1000 and request.reduce_walking_dates == []
    assert solve(request).status == "proven_conflict"


def test_severe_weather_candidate_confirms_with_warning(planning_sessions):
    with planning_sessions.begin() as session:
        job = enqueue(session, [("place:park", "must")], document(transport_modes=["walk", "taxi"]))
    handlers = HandlerRegistry()
    handlers.register("plan", make_handler(provider=transfers(), weather=Forecast(text_day="暴雨")))
    assert Worker(planning_sessions, handlers=handlers).run_once(job_id=job.job_id)
    saved = candidate(planning_sessions, job.job_id)
    warning = next(row for row in saved.assumptions if row["code"] == "weather_severe")
    assert warning["warning"] == f"预报 {str(DAY)[5:]} 暴雨，建议考虑改日期或减少当天行程。"
    assert saved.status == "confirmable" and saved.day["activities"][0]["item_id"] == "place:park"
    assert saved.day["transfers"][0]["estimate"]["mode"] == "taxi"
    with planning_sessions() as session:
        confirmed, _ = confirm(session, saved.trip_id, OWNER_REF, frozen_body(session, saved))
        assert warning in confirmed.itinerary_version.content["assumptions"]


def test_replan_fetches_only_scoped_forecast_and_keeps_prior_day_note(db_session, planning_catalog):
    second = DAY + timedelta(days=1)
    planning_catalog.opening("park", day=second)
    doc = trip_document()
    selections = [("place:park", "must")]
    prior = trip_prepared(db_session, selections, doc, nights=[overnight()], weather=Forecast(text_day="小雨"))
    days = candidate_days(prior, solved(prior).schedule)
    notes = candidate_assumptions(prior, days)
    context = {"base": {"days": days, "assumptions": notes, "costs": candidate_costs(prior, days)}, "base_document": doc,
               "base_preparation": prior, "states": {}, "scope": {"dates": [str(second)]}}
    weather = Forecast(text_day="晴", temp_max=36)
    snapshot = trip_prepared(db_session, selections, doc, nights=[overnight()], replan=context, weather=weather)
    assert weather.dates == [second]
    assert snapshot["planner_input"]["reduce_walking_dates"] == [str(second)]
    updated = candidate_assumptions(snapshot, candidate_days(snapshot, solved(snapshot).schedule))
    assert [(row["date"], row["code"]) for row in updated if row["code"] in ("weather_rain", "weather_hot")] == [
        (str(DAY), "weather_rain"), (str(second), "weather_hot")]
