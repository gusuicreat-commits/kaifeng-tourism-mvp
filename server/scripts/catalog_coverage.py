"""Audit the default visitor's catalog coverage on selected Shanghai business dates."""
import argparse
import json
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import text

from bianliang.content.show_schedule import CONFLICT, sessions_on
from bianliang.planning.park_durations import ancestor_park
from bianliang.planning.show_durations import ShowDurations
from bianliang.content.opening import SHANGHAI, opening_identity
from bianliang.db import SessionLocal
from bianliang.planning.availability import (
    available_prices, available_supply, opening_window, session_window,
)
from bianliang.planning.costs import ticket_candidates, ticket_coverage
from bianliang.planning.facts import Facts, load_facts, usable
from bianliang.planning.free_time import catalog_options
from bianliang.planning.meals import authorized_meals
from bianliang.planning.opening_checks import place_hours
from bianliang.providers.coordinates import gcj02_point


METRIC_KIND = {
    "place_opening": "place",
    "place_admission": "place",
    "vendor_price": "vendor",
    "vendor_opening": "vendor",
    "vendor_meal_with_price": "vendor",
    "food_with_supplier": "food",
    "food_with_priced_meal": "food",
    "program_with_session": "program",
    "program_with_dated_session": "program",
    "program_with_regular_session": "program",
    "regular_show_schedule_conflict": "program",
    "free_time_vendor_candidate": "vendor",
}


def catalog_inventory(facts):
    groups = defaultdict(dict)
    for item in facts.rows["catalog"].values():
        kind = item["item_type"]
        identity = item[kind + "_id"]
        target = facts.get(kind, identity)
        if (item["publish_status"] == "published" and target
                and target["publish_status"] == "published"):
            groups[kind][identity] = item["title"]
    return groups


def open_segments(facts, place_id, day):
    if not usable(facts.get("place", place_id)):
        return []
    result = []
    for rule in facts.opening(place_id, day):
        window = opening_window(facts, rule, day)
        if window:
            result.append((rule, window))
    return result


def fits_meal(windows, meals, periods):
    for meal in meals:
        if meal["meal"] not in periods:
            continue
        for _, (opens, closes, last_entry) in windows:
            start = max(opens, meal["start"])
            if (last_entry is None or start <= last_entry) and start + meal["stay_min"] <= min(closes, meal["end"]):
                return True
    return False


def covered_on(facts, catalog, day):
    covered = {name: set() for name in METRIC_KIND}
    pass_coverage = ticket_coverage(facts)
    ticket_prices = {}
    party = {"size": 1}
    for identity in catalog["place"]:
        windows = open_segments(facts, identity, day)
        if not windows:
            continue
        covered["place_opening"].add(identity)
        for rule, _ in windows:
            detail = {"place_id": identity, **opening_identity(rule)}
            candidates = ticket_candidates(facts, detail, day, party, set(), coverage=pass_coverage, prices=ticket_prices)
            if not any(choice.price and choice.price["known"] for choice in candidates):
                break
        else:
            covered["place_admission"].add(identity)

    meals = authorized_meals({}, day)
    for identity in catalog["vendor"]:
        vendor = facts.get("vendor", identity)
        if not usable(vendor) or not usable(facts.get("place", vendor["place_id"])):
            continue
        windows = open_segments(facts, vendor["place_id"], day)
        if windows:
            covered["vendor_opening"].add(identity)
        if not available_prices(facts, "vendor", identity, day):
            continue
        covered["vendor_price"].add(identity)
        if fits_meal(windows, meals, vendor.get("meal_periods") or []):
            covered["vendor_meal_with_price"].add(identity)

    for row in facts.rows["supply"].values():
        vendor_id, food_id = row["vendor_id"], row["food_id"]
        if food_id in catalog["food"] and vendor_id in catalog["vendor"] and available_supply(facts, row, day):
            covered["food_with_supplier"].add(food_id)
            if vendor_id in covered["vendor_meal_with_price"]:
                covered["food_with_priced_meal"].add(food_id)
    for item, _, vendor, *_ in catalog_options(facts, {}, day, set(), set(), []):
        if item["item_type"] == "vendor" and vendor["vendor_id"] in covered["vendor_meal_with_price"]:
            covered["free_time_vendor_candidate"].add(vendor["vendor_id"])
    durations = ShowDurations(facts)
    for program_id in catalog["program"]:
        rows, reason = sessions_on(facts, program_id, day)
        if reason == CONFLICT:
            covered[CONFLICT].add(program_id)
        for row in rows:
            basis = row.get("schedule_basis", "dated")
            estimate = None
            stage = facts.get("place", row["stage_place_id"])
            if basis == "regular":
                program = facts.get("program", program_id)
                if not row["stage_place_id"]:
                    stage = ancestor_park(facts, program["place_id"]) or facts.get("place", program["place_id"])
                estimate = durations.for_session(program, row, day)
            if usable(stage) and session_window(facts, row, day, estimated_minutes=estimate and estimate["minutes"]):
                covered["program_with_session"].add(program_id)
                covered[f"program_with_{basis}_session"].add(program_id)
    return covered


def report(days):
    with SessionLocal() as session, session.begin():
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        facts = Facts(load_facts(session))
    return summarize_coverage(facts, days)


def summarize_coverage(facts, days):
    catalog = catalog_inventory(facts)
    missing_points = []
    for identity, name in sorted(catalog["place"].items()):
        place = facts.get("place", identity)
        if not gcj02_point(place["longitude"], place["latitude"], place["coordinate_system"]):
            missing_points.append(name)

    def titles(kind, identities):
        return sorted(catalog[kind][identity] for identity in identities)

    result = {"catalog": {key: len(items) for key, items in catalog.items()}, "places_without_coordinates": missing_points,
              "dates": {}}
    previous = None
    for day in sorted(set(days)):
        coverage = covered_on(facts, catalog, day)
        summary = {key: len(ids) for key, ids in coverage.items()}
        summary["programs_with_conflicting_regular_schedules"] = titles("program", coverage[CONFLICT])
        open_unpriced = coverage["place_opening"] - coverage["place_admission"]
        summary["open_places_without_full_estimate"] = titles("place", open_unpriced)
        no_window = catalog["place"].keys() - coverage["place_opening"]
        closed = set()
        for key in no_window:
            issue = place_hours(facts, key, day, {"start": "00:00", "end": "24:00"})
            if issue and issue["reason"] == "closed":
                closed.add(key)
        summary["confirmed_closed_places"] = titles("place", closed)
        summary["places_without_confirmed_hours"] = titles("place", no_window - closed)
        summary["unpriced_vendors"] = titles("vendor", catalog["vendor"].keys() - coverage["vendor_price"])
        summary["foods_without_supplier"] = titles("food", catalog["food"].keys() - coverage["food_with_supplier"])
        summary["supplied_foods_without_priced_meal"] = titles(
            "food", coverage["food_with_supplier"] - coverage["food_with_priced_meal"])
        if previous is not None:
            summary["lost_since_previous_date"] = {
                key: titles(METRIC_KIND[key], previous[key] - ids)
                for key, ids in coverage.items() if key != "place_admission" and previous[key] - ids
            }
        result["dates"][str(day)] = summary
        previous = coverage
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dates", nargs="*", type=date.fromisoformat, help="YYYY-MM-DD (defaults to the next 31 days)")
    args = parser.parse_args()
    today = datetime.now(SHANGHAI).date()
    days = args.dates or [today + timedelta(days=offset) for offset in range(31)]
    print(json.dumps(report(days), ensure_ascii=False, indent=2))
