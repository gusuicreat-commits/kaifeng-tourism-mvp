from datetime import date
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from bianliang.content.maintenance.opening_segments import segment_overlap
from bianliang.content.maintenance.records import record_schema
from bianliang.content.opening import REGULAR_KIND, effective_opening_rules
from bianliang.planning.availability import opening_window
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.prepare import Preparation
from bianliang.planning.review import review
from bianliang.planning.timing_notices import opening_reason
from tests.maintenance_helpers import fact, import_records, maintainer, publish, validate
from tests.planning_helpers import DAY, PlanningCatalog, document, prepared
from tests.test_planning_review import solved
from tests.test_workspace import OWNER


def regular(identity, start, end, **fields):
    return {**fact(regular_rule_id=identity, place_id="restaurant", valid_from=str(DAY),
                   weekdays=list(range(1, 8)), opens_time=start, closes_time=end), **fields}


def bundle(rows):
    return {"format": "review-bundle/v2", "records": rows}


@pytest.fixture
def restaurant(client, db_session, maintainer):
    catalog = PlanningCatalog(db_session)
    for place in ("start", "end", "park", "restaurant"):
        catalog.place(place)
    catalog.opening("park")
    catalog.vendor("vendor", "restaurant")
    catalog.food("food_wb_000001", ["vendor"])
    rows = [regular("lunch", "11:00", "14:30", last_entry_time="14:00"),
            regular("dinner", "17:00", "21:30", segment=2, last_entry_time="20:45")]
    publish(client, validate(client, import_records(client, REGULAR_KIND, bundle(rows))))


@pytest.mark.parametrize("meal,start,end,minutes,expected_rule", [
    ("lunch", "11:00", "14:30", 90, "lunch"), ("dinner", "17:00", "21:30", 90, "dinner"),
    ("lunch", "15:30", "16:30", 30, None), ("lunch", "14:00", "16:00", 90, None),
])
def test_solve_meal_inside_one_segment(db_session, restaurant, meal, start, end, minutes, expected_rule):
    slot = {"meal": meal, "date": str(DAY), "window": {"start": start, "end": end}, "stay_min": minutes}
    doc = document(day_windows={"default": {"start": "09:00", "end": "21:30"}, "overrides": {}},
                   meal_authorizations={"meals": [slot]})
    snapshot = prepared(db_session, [("place:park", "must")], doc)
    schedule = solved(snapshot)
    options = [row for row in snapshot["activities"] if row.get("meal_pick")]
    if expected_rule is None:
        assert options == []
        return
    option, = options
    detail = snapshot["activity_details"][option["activity_id"]]
    assert detail["opening_rule_ids"] == [expected_rule]
    selected, = [row for row in schedule if row["activity_id"] == option["activity_id"]]
    assert option["earliest_start"] <= selected["start"] < selected["end"] <= option["latest_end"]
    selected.update(start=840, end=930)
    assert "opening_window" in {issue["code"] for issue in review(snapshot, schedule)["issues"]}


@pytest.mark.parametrize("basis", ["regular", "dated"])
def test_same_vendor_can_serve_both_meals_in_one_schedule(client, db_session, restaurant, basis):
    slots = [("lunch", "11:00", "14:30"), ("dinner", "17:00", "21:30")]
    if basis == "dated":
        rows = [fact(rule_id=f"dated-{meal}", place_id="restaurant", business_date=str(DAY),
                     opens_at=f"{DAY}T{start}+08:00", closes_at=f"{DAY}T{end}+08:00")
                for meal, start, end in slots]
        publish(client, validate(client, import_records(client, "opening_rule", rows)))
    doc = document(day_windows={"default": {"start": "09:00", "end": "21:30"}, "overrides": {}},
                   meal_authorizations={"meals": [{"meal": meal, "date": str(DAY), "stay_min": 90,
                                                   "window": {"start": start, "end": end}} for meal, start, end in slots]})
    snapshot = prepared(db_session, [("place:park", "must")], doc)
    schedule = solved(snapshot)
    by_slot = {}
    for row in schedule:
        detail = snapshot["activity_details"].get(row["activity_id"], {})
        if detail.get("vendor_id") == "vendor":
            assert detail["opening_basis"] == basis
            identity, = detail["opening_rule_ids"]
            by_slot[identity] = (row["start"], row["end"])
    prefix = "dated-" if basis == "dated" else ""
    assert set(by_slot) == {prefix + "lunch", prefix + "dinner"}
    for meal, opens, closes in (("lunch", 660, 870), ("dinner", 1020, 1290)):
        start, end = by_slot[prefix + meal]
        assert opens <= start < end <= closes and end - start == 90


def test_segment_sources_order_and_partial_closure(client, db_session, restaurant):
    extra = regular("earlier-source", "10:00", "22:00")
    publish(client, validate(client, import_records(client, REGULAR_KIND, [extra], csv_format=True)))
    path = f"/api/v2/catalog/vendor:vendor?date={DAY}"
    lunch, dinner = client.get(path, headers=OWNER).json()["opening"]["items"]
    assert [(row["segment"], row["rule_ids"], row["opens_at"][11:16], row["closes_at"][11:16],
             row["last_entry_at"][11:16]) for row in (lunch, dinner)] == [
        (1, ["earlier-source", "lunch"], "11:00", "14:30", "14:00"), (2, ["dinner"], "17:00", "21:30", "20:45")]
    assert all(row["sources"][0]["source_id"] == "planning-fixture" for row in (lunch, dinner))
    withdrawal = {"operation": "withdraw", "object_id": "lunch", "base_revision": 1, "payload": {}}
    rejected = validate(client, import_records(client, REGULAR_KIND, [withdrawal]), expected="draft")
    assert rejected["errors"][0]["code"] == "overlapping_opening_segments"
    closure = regular("closed-lunch", None, None, closed=True)
    publish(client, validate(client, import_records(client, REGULAR_KIND, [closure])))
    facts = Facts(load_facts(db_session))
    rules = {rule["segment"]: rule for rule in facts.opening("restaurant", DAY)}
    assert rules[1]["closed"] and opening_window(facts, rules[1], DAY) is None
    assert opening_window(facts, rules[2], DAY) == (1020, 1290, 1245)
    snapshot = {"available_facts": facts.rows, "activity_details": {"visit": {"place_id": "restaurant"}}}
    options = [{"activity_id": "visit"}]
    assert "17:00–21:30" in opening_reason(snapshot, options, str(DAY), 930, 930, "门店", "下午")
    facts.rows[REGULAR_KIND]["dinner"]["opens_time"] = None
    preparation = Preparation("split", [], {}, [], DAY, facts.rows, None)
    assert not preparation.opening_rules("restaurant")
    assert preparation.opening_gap_reason("restaurant", "unknown") == "unknown"
    assert opening_reason(snapshot, options, str(DAY), 930, 930, "门店", "下午") is None


def test_overlap_in_batch_and_against_published_rules(client, db_session, maintainer):
    PlanningCatalog(db_session).place("restaurant")
    lunch = regular("lunch", "11:00", "14:30")
    dinner = regular("dinner", "14:29", "21:00", segment=2)
    for rows in ([lunch, dinner], [dinner]):
        rejected = validate(client, import_records(client, REGULAR_KIND, bundle(rows)), expected="draft")
        assert {error["code"] for error in rejected["errors"]} == {"overlapping_opening_segments"}
        assert rejected["errors"][0]["business_date"] == str(DAY)
        assert set(rejected["errors"][0]["rule_ids"]) == {"lunch", "dinner"}
        if len(rows) == 2:
            publish(client, validate(client, import_records(client, REGULAR_KIND, [lunch])))
    touching = {**dinner, "opens_time": "14:30"}
    publish(client, validate(client, import_records(client, REGULAR_KIND, [touching])))


def test_publish_rechecks_new_cross_segment_conflict(client, db_session, maintainer):
    PlanningCatalog(db_session).place("restaurant")
    first = validate(client, import_records(client, REGULAR_KIND, [regular("a", "11:00", "14:30")]))
    second = validate(client, import_records(client, REGULAR_KIND, [regular("b", "14:00", "18:00", segment=2)]))
    publish(client, first)
    rejected = publish(client, second, status=409)
    assert rejected["detail"] == "publication_validation_failed"
    assert rejected["errors"][0]["code"] == "overlapping_opening_segments"


def test_review_bundle_segment_contract_matches_import():
    path = Path(__file__).resolve().parents[2] / "docs/contracts/review-bundle-v2-regular-opening.schema.json"
    contract = json.loads(path.read_text())["$defs"]["fields"]["properties"]["segment"]
    runtime = record_schema(REGULAR_KIND).model_json_schema()["properties"]["segment"]
    for field in ("type", "minimum", "maximum", "default"):
        assert contract[field] == runtime[field]


@pytest.mark.parametrize("segment", [0, -1, None, True, "2", 2.5, 2**31])
def test_segment_requires_positive_integer(segment):
    with pytest.raises(ValidationError):
        record_schema(REGULAR_KIND).model_validate(regular("bad", "10:00", "14:00", segment=segment))


def test_overlap_respects_date_season_and_weekday():
    winter = regular("winter", "10:00", "14:00", segment=1, season_start_md="12-01", season_end_md="02-29")
    leap = regular("leap", "13:00", "15:00", segment=2, season_start_md="02-29", season_end_md="02-29",
                   weekdays=[7], effective_from="2033-01-01T00:00:00+08:00")
    conflict = segment_overlap([winter, leap])
    witness = date.fromisoformat(conflict["business_date"])
    assert witness > date(2033, 1, 1) and (witness.month, witness.day, witness.isoweekday()) == (2, 29, 7)
    assert not segment_overlap([{**winter, "weekdays": [1]}, leap])
    assert not segment_overlap([{**winter, "valid_to": "2032-12-31"}, leap])
    assert not segment_overlap([{**winter, "season_end_md": "02-28"}, leap])


def test_implicit_segment_keeps_old_intersection():
    rows = [regular("a", "10:00", "22:00"), regular("b", "11:00", "21:00")]
    window, = effective_opening_rules("restaurant", DAY, [], rows)
    assert (window["opens_at"].hour, window["closes_at"].hour, window["rule_ids"]) == (11, 21, ["a", "b"])
    window, = effective_opening_rules("restaurant", DAY, [], [rows[0], regular("c", "08:00", "09:00")])
    assert window["opens_at"] is None and window["closes_at"] is None


def test_overnight_second_window_and_dated_override(client, db_session, restaurant):
    night = {"operation": "update", "object_id": "dinner", "base_revision": 1, "payload": {
        "opens_time": "18:30", "closes_time": "02:00", "closes_next_day": True,
        "last_entry_time": "01:00", "last_entry_next_day": True}}
    publish(client, validate(client, import_records(client, REGULAR_KIND, [night])))
    dated = [fact(rule_id="dated-lunch", place_id="restaurant", business_date=str(DAY),
                  opens_at=f"{DAY}T11:00+08:00", closes_at=f"{DAY}T14:30+08:00"),
             fact(rule_id="dated-night", place_id="restaurant", business_date=str(DAY),
                  opens_at=f"{DAY}T18:30+08:00", closes_at="2026-11-18T02:00+08:00",
                  last_entry_at="2026-11-18T01:00+08:00")]
    for basis in ("regular", "dated"):
        if basis == "dated":
            publish(client, validate(client, import_records(client, "opening_rule", dated)))
        facts = Facts(load_facts(db_session))
        lunch, dinner = facts.opening("restaurant", DAY)
        assert lunch["basis"] == dinner["basis"] == basis
        assert dinner.get("segment") == (2 if basis == "regular" else None)
        assert dinner["closes_at"].isoformat() == "2026-11-18T02:00:00+08:00"
        assert dinner["last_entry_at"].isoformat() == "2026-11-18T01:00:00+08:00"
        assert opening_window(facts, dinner, DAY) == (1110, 1440, 1440)
        snapshot = {"available_facts": facts.rows, "activity_details": {"visit": {"place_id": "restaurant"}}}
        reason = opening_reason(snapshot, [{"activity_id": "visit"}], str(DAY), 930, 930, "门店", "此时")
        assert reason == "门店此时不营业（营业 11:00–14:30、18:30–次日 02:00）"
