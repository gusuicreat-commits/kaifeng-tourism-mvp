import argparse
import json
from collections import Counter, defaultdict
from datetime import date, time
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
from ortools.sat.python import cp_model
from psycopg.rows import dict_row

from bianliang.planner.contract import PlannerInput, ScheduledActivity
from bianliang.planner.scoring import Stages
from bianliang.planner.solver import Model, solve
from bianliang.planning import meal_candidates
from bianliang.planning.prepare import prepare
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import meal_coverage, review
from bianliang.planning.transfers import Estimate
from bianliang.providers.amap import AmapTransferProvider, point_text
from bianliang.requirements.defaults import daily_window


def load(version_id):
    with psycopg.connect(host="127.0.0.1", port=5433, user="bianliang", dbname="bianliang_demo",
                         options="-c default_transaction_read_only=on", row_factory=dict_row) as connection:
        version = connection.execute("""
            SELECT v.created_at, v.content->'days' AS published_days, s.fact_snapshot, s.requirement_document
            FROM itinerary_versions v JOIN planning_input_snapshots s USING (input_snapshot_id)
            WHERE v.itinerary_version_id = %s
        """, (version_id,)).fetchone()
        if not version:
            raise SystemExit("Itinerary version not found in bianliang_demo")
        routes = connection.execute("""
            SELECT snapshot_id, params, data->'modes' AS modes
            FROM provider_snapshots
            WHERE provider = 'amap' AND capability = 'route' AND status = 'ok'
              AND fetched_at <= %s AND valid_until >= %s
            ORDER BY fetched_at, snapshot_id
        """, (version["created_at"], version["created_at"])).fetchall()
    return version, routes


def route_key(origin, destination, mode, day=None, departure=None):
    return (origin, destination, mode, day, departure) if mode == "transit" else (origin, destination, mode)


class CachedRoutes:
    def __init__(self, rows):
        self.rows = {}
        for row in rows:
            params = row["params"]
            # 公共路程记录不存日期和时段（只有公交按日期和时段区分）
            key = route_key(params["origin"], params["destination"], params["mode"], params.get("date"), params.get("time"))
            self.rows[key] = SimpleNamespace(snapshot_id=row["snapshot_id"], status="ok", data={"modes": row["modes"]})

    def route(self, origin, destination, mode, day, departure, **_):
        bucket = departure.replace(minute=departure.minute // 30 * 30).strftime("%H:%M")
        key = route_key(point_text(origin), point_text(destination), mode, str(day), bucket)
        return self.rows.get(key) or SimpleNamespace(status="empty", snapshot_id=None)


class ReplayTransfers:
    def __init__(self, frozen, cache, document):
        self.frozen = {(row["date"], row["from_loc"], row["to_loc"]): row for row in frozen["transfers"]}
        departures = {day["date"]: time.fromisoformat(daily_window(document, date.fromisoformat(day["date"]))["start"])
                      for day in frozen["days"]}
        self.cache = AmapTransferProvider(CachedRoutes(cache), departure_time=departures[frozen["date"]],
                                          departure_by_date=departures)
        self.lookups = {}

    def estimate(self, origin, destination, modes, day):
        key = (str(day), origin.loc_id, destination.loc_id)
        row = self.frozen.get(key)
        if row and row["mode"] in modes:
            self.lookups[key] = "frozen"
            return Estimate(row["minutes"], row["mode"], row["source_ref"])
        result = self.cache.estimate(origin, destination, modes, day)
        self.lookups[key] = "saved_cache" if isinstance(result, Estimate) else "missing"
        return result


class FrozenWeather:
    def __init__(self, rows):
        self.days = {row["date"]: row for row in rows}

    def qweather_daily(self, _lon, _lat, day):
        row = self.days[str(day)]
        return SimpleNamespace(reason=row.get("reason"), error=None, status=row["status"],
                               model_dump=lambda **_: dict(row))

    def coordinate_gap(self, _point, day):
        return self.qweather_daily(None, None, day)


def meal_rows(snapshot, schedule):
    needs = {row["need_id"]: row["meal"] for row in snapshot["meal_needs"]}
    facts = snapshot["available_facts"]
    actual = [row for day in candidate_days(snapshot, schedule) for row in day["activities"] if row.get("dining")]
    occupied = snapshot["planner_input"].get("occupied_dining", [])
    for row in actual:
        if not row["satisfies_meals"]:
            continue
        selected = row["dining"]
        peers = [other for other in actual if other is not row]
        heavy = any(other["date"] == row["date"] and other["dining"]["vendor_id"] == selected["vendor_id"]
                    and any(left != right for left in row["satisfies_meals"] for right in other["satisfies_meals"])
                    for other in peers)
        others = [other["dining"] for other in peers] + occupied
        vendor_id, dish_id = selected["vendor_id"], selected.get("dish_id")
        light = False
        if row.get("meal_pick"):
            heavy |= any(other["vendor_id"] == vendor_id and dish_id and other.get("dish_id") == dish_id for other in others)
            light = any(other["vendor_id"] == vendor_id or dish_id and other.get("dish_id") == dish_id for other in others)
        vendor = facts["vendor"].get(vendor_id, {})
        for slot in row["satisfies_meals"]:
            yield {"date": row["date"], "meal": needs[slot], "activity_id": row["activity_id"], "source": row["origin"],
                   "vendor": facts["place"].get(vendor.get("place_id"), {}).get("name"), "vendor_id": vendor_id,
                   "dish": facts["food"].get(dish_id, {}).get("name"), "tier": "heavy" if heavy else "light" if light else "none",
                   "note": row.get("meal_note")}


def replay(version, cache):
    frozen = version["fact_snapshot"]
    document = version["requirement_document"]
    routes = ReplayTransfers(frozen, cache, document)
    by_dish = {}
    available = getattr(meal_candidates, "_available_ranked_candidates", None)

    def capture(preparation, meal, **kwargs):
        candidates = available(preparation, meal, **kwargs)
        dish_vendors = defaultdict(set)
        for candidate in candidates.values():
            dish_vendors[candidate[6].name].add(candidate[2])
        by_dish[(str(preparation.day), meal["meal"])] = {dish: len(vendors) for dish, vendors in dish_vendors.items()}
        return candidates

    def build():
        return prepare(frozen["input_snapshot_id"], frozen["entries"], document, frozen["participating_groups"],
                       date.fromisoformat(frozen["date"]), frozen["available_facts"], routes,
                       lodging={key: frozen[key] for key in ("overnights", "commitments")},
                       expense_context=frozen["expense_context"],
                       weather=FrozenWeather(frozen["weather"]), coverage_exceptions=frozen["coverage_exceptions"],
                       interest_snapshot_id=frozen["interest_snapshot_id"])

    if available:
        with patch.object(meal_candidates, "_available_ranked_candidates", capture):
            snapshot = build()
    else:
        snapshot = build()
    return snapshot, by_dish, Counter(routes.lookups.values())


def zero_heavy_witness(planner_input, published_days):
    from bianliang.planner.meals import daily_vendor_groups, heavy_meal_terms, light_meal_terms
    from bianliang.planner.scoring import conjunction

    published = [row for day in published_days for row in day["activities"]]
    retained = {row["activity_id"] for row in published if not row.get("meal_pick")}
    target_meals = {need_id for row in published if row.get("meal_pick") for need_id in row["satisfies_meals"]}
    activities = [row for row in planner_input["activities"] if row["meal_pick"] or row["activity_id"] in retained]
    problem = PlannerInput.model_validate({**planner_input, "activities": activities})
    started = monotonic()
    model = Model(problem)
    model.activities()
    model.route()
    heavy = heavy_meal_terms(model, daily_vendor_groups(model), conjunction)
    light = light_meal_terms(model, heavy, conjunction)
    for identity in retained:
        model.cp.add(model.intervals[identity].present == 1)
    for identity in target_meals:
        model.cp.add(model.meal_hits[identity] == 1)
    ranked = [model.intervals[row.activity_id].present for row in problem.activities if row.meal_pick]
    model.cp.add(sum(ranked) == len(target_meals))
    model.cp.add(sum(heavy.values()) == 0)
    solver, status = Stages(model, started).run(sum(light))
    schedule = []
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        schedule = [ScheduledActivity(activity_id=identity, date=model.object_dates[identity],
                                      start=solver.value(interval.start), end=solver.value(interval.end))
                    for identity, interval in model.intervals.items() if solver.boolean_value(interval.present)]
    return solver.status_name(status), round(monotonic() - started, 3), schedule


def print_schedule(snapshot, schedule):
    checked = review(snapshot, schedule)
    coverage = {row["need_id"]: row["satisfied"] for row in meal_coverage(snapshot, schedule)}
    print(json.dumps({**checked, "meal_coverage": coverage}, ensure_ascii=False))
    for meal in meal_rows(snapshot, schedule):
        print(json.dumps(meal, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description="Read only the local demo snapshot and replay it in memory.")
    parser.add_argument("--version", default="15a4aded-e235-41b5-a1a7-88027f398646")
    parser.add_argument("--frozen", action="store_true", help="Solve the original pruned input without rebuilding it.")
    parser.add_argument("--witness", action="store_true", help="Also check full meal coverage with zero heavy repeats.")
    args = parser.parse_args()
    version, cache = load(args.version)
    frozen = version["fact_snapshot"]
    snapshot, by_dish, lookups = (frozen, {}, {}) if args.frozen else replay(version, cache)
    for row in snapshot["assumptions"]:
        if row["code"] != "meal_candidates_pruned":
            continue
        identity = f"meal:{row['date']}:{row['meal']}"
        vendors = {option["dining"]["vendor_id"] for option in snapshot["activities"]
                   if option.get("meal_pick") and identity in option["satisfies_meals"]}
        counts = {key: row[key] for key in ("date", "meal", "available", "available_vendors", "kept") if key in row}
        print(json.dumps({**counts, "vendors": len(vendors), "available_by_dish": by_dish.get((row["date"], row["meal"]))},
                         ensure_ascii=False))
    planner_input = snapshot["planner_input"]
    if planner_input is None:
        raise SystemExit(f"Preparation did not produce a planner input: {snapshot['business_result']}")
    milestones = []
    fix = Stages.fix
    started = monotonic()

    def timed_fix(stages, constraint, name):
        milestones.append((name, round(monotonic() - started, 3)))
        return fix(stages, constraint, name)

    with patch.object(Stages, "fix", timed_fix):
        result = solve(PlannerInput.model_validate(planner_input))
    print(json.dumps({"version": args.version, "budget_seconds": planner_input["budget"]["max_seconds"],
                      "solve_seconds": round(result.solve_seconds, 3), "status": result.status,
                      "stop_reason": result.stop_reason, "routes": lookups, "milestones": milestones,
                      "meal_reasons": result.meal_reasons}, ensure_ascii=False))
    if result.status == "feasible":
        print_schedule(snapshot, result.schedule)
    if args.witness:
        status, seconds, schedule = zero_heavy_witness(planner_input, version["published_days"])
        print(json.dumps({"zero_heavy_witness": status, "solve_seconds": seconds}))
        if schedule:
            print_schedule(snapshot, schedule)


if __name__ == "__main__":
    main()
