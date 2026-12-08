import argparse
import json
import os
import random
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from math import ceil
from pathlib import Path
from statistics import median
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER))
DATABASE = "postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_p2"
if __name__ == "__main__":
    os.environ["BL_DATABASE_URL"] = DATABASE

from bianliang.jobs import service as jobs
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.jobs.schemas import CreateJob
from bianliang.jobs.worker import Worker
from bianliang.planner import scoring
from bianliang.planner.contract import Budget, PlannerInput, is_in_park_meal_row
from bianliang.planner.park_time import breakdown
from bianliang.planner.solver import solve
from bianliang.planning.availability import available_supply, session_window
from bianliang.planning.costs import candidate_costs
from bianliang.planning.facts import Facts, load_facts, usable
from bianliang.planning.handler import make_handler
from bianliang.planning.meals import MEAL_LABELS
from bianliang.planning.models import CandidatePlan
from bianliang.planning.opening_checks import place_hours
from bianliang.planning.presentation import candidate_days
from bianliang.planning.review import meal_coverage, review
from bianliang.planning.transfers import Estimate
from bianliang.providers.amap import point_text
from bianliang.providers.coordinates import gcj02_point
from bianliang.providers.models import ProviderSnapshot
from bianliang.workspace import service as workspace
from bianliang.workspace.lodging import put_overnight
from bianliang.workspace.lodging_schemas import OvernightWrite
from bianliang.workspace.schemas import BasketItemWrite

from tools import baseline_scenarios as rf0


OUTPUT = SERVER.parent / "out" / "p2"
SEED = 20261127
PARKS = (rf0.GARDEN[0], "place:pl_wb_000002")
REPEAT_LAYERS = {"heavy_meal_repeats", "light_meal_repeats"}
VARIANTS = {"B": "避免重复", "C": "榜单名次", "D": "园内就餐"}
METRICS = {"ride_min": "车内分钟", "walking_m": "已知步行估算米",
           "travel_min": "市内转场分钟", "wait_min": "候车、停靠间及园内等候分钟"}


@dataclass(frozen=True)
class Sample:
    identity: str
    scenario: rf0.Scenario
    pace: str | None = None
    meal_plan: str | None = None
    park: str | None = None
    downtown: bool = False

    def dates(self):
        first = date.fromisoformat(self.scenario.first)
        last = date.fromisoformat(self.scenario.last or self.scenario.first)
        return [first + timedelta(days=offset) for offset in range((last - first).days + 1)]


class MixedTransfers(rf0.DistanceTransfers):
    def estimate(self, origin, destination, modes, day):
        estimate = super().estimate(origin, destination, ["taxi"], day)
        if not isinstance(estimate, Estimate) or "walk" not in modes or estimate.source_ref["distance_m"] > 1000:
            return estimate
        meters = estimate.source_ref["distance_m"]
        return Estimate(ceil(meters / 80), "walk", {"kind": "p2_straight_line_walk", "walking_m": meters})


def eligible_pools(facts, dates, start, end):
    window = {"start": start, "end": end}
    pools = defaultdict(list)
    for identity, item in sorted(facts.rows["catalog"].items()):
        if item["publish_status"] != "published":
            continue
        kind = item["item_type"]
        if kind == "place":
            place = facts.get("place", item["place_id"])
            if usable(place) and not place["parent_place_id"] and all(
                    place.get(key) is not None for key in ("latitude", "longitude")) and any(
                    place_hours(facts, place["place_id"], day, window) is None for day in dates):
                pools[kind].append(identity)
        elif kind == "program":
            program = facts.get("program", item["program_id"])
            if usable(program) and any(session_window(facts, row, day) for row in
                                       facts.find("session", program_id=program["program_id"]) for day in dates):
                pools[kind, program["place_id"]].append(identity)
        elif kind == "food":
            if any(available_supply(facts, row, day)
                   and vendor_open(facts, row["vendor_id"], day, window)
                   for row in facts.find("supply", food_id=item["food_id"]) for day in dates):
                pools["eat"].append(identity)
        elif kind == "vendor" and any(vendor_open(facts, item["vendor_id"], day, window) for day in dates):
            pools["eat"].append(identity)
    return pools


def vendor_open(facts, identity, day, window):
    vendor = facts.get("vendor", identity)
    return (usable(vendor) and vendor["place_id"] and bool(vendor["meal_periods"])
            and place_hours(facts, vendor["place_id"], day, window) is None)


def generated(facts):
    rng = random.Random(SEED)
    pools_by_window = {}
    index = 0
    for length in (1, 2, 3):
        for pace in ("more", "balanced", "relaxed"):
            for has_park in (False, True):
                for meal_plan in ("three", "lunch_dinner"):
                    for replicate in range(2):
                        index += 1
                        first = date(2026, 11, 21) + timedelta(days=rng.randrange(6 - length))
                        last = first + timedelta(days=length - 1)
                        dates = [first + timedelta(days=offset) for offset in range(length)]
                        start, end = ("07:30" if meal_plan == "three" else "09:00"), "21:30"
                        key = first, last, start, end
                        if key not in pools_by_window:
                            pools_by_window[key] = eligible_pools(facts, dates, start, end)
                        pools = pools_by_window[key]
                        play_count, food_count = 2 + (index - 1) % 5, (index * 3 + length) % 5
                        park = PARKS[(index // 4 + replicate) % len(PARKS)] if has_park else None
                        play = [(park, "must")] if park else []
                        if park and replicate and (programs := pools["program", park.split(":", 1)[1]]):
                            play.append((rng.choice(programs), "want", 1))
                        places = [identity for identity in pools["place"] if identity not in PARKS]
                        for item in rng.sample(places, play_count - len(play)):
                            play.append((item, "want") if play else (item, "must"))
                        eat = [(item, "want") for item in rng.sample(pools["eat"], food_count)]
                        scenario = rf0.Scenario(str(first), tuple(play + eat), str(last) if length > 1 else None, start, end)
                        yield Sample(f"G{index:03}", scenario, pace, meal_plan, park, downtown=bool(replicate))


def create_job(session, sample):
    if sample.pace is None:
        return rf0.create_initial_job(session, sample.scenario)
    scenario = sample.scenario
    trip = workspace.create_trip(session, rf0.OWNER, "kaifeng")
    anchor = rf0.OVERNIGHT if sample.downtown else rf0.NORTH_STATION
    changes = [rf0.change("dates", {"start_date": scenario.first, "end_date": scenario.last or scenario.first}),
               rf0.change("day_windows", scenario.day_windows()), rf0.change("start_point", anchor),
               rf0.change("end_point", anchor), rf0.change("party", {"size": 2, "breakdown": {"adult": 2}}),
               rf0.change("transport_modes", ["walk", "taxi"]), rf0.change("budget", state="unlimited"),
               rf0.change("pace", sample.pace)]
    if sample.meal_plan == "lunch_dinner":
        changes.append(rf0.change("meal_authorizations", {"meals": [
            {"date": str(day), "meal": meal} for day in sample.dates() for meal in ("lunch", "dinner")]}))
    rf0.apply_conditions(session, trip, changes)
    for day in sample.dates()[:-1]:
        put_overnight(session, trip.trip_id, rf0.OWNER, day, OvernightWrite(
            expected_lodging_revision=trip.lodging_revision, kind="custom_location", place=rf0.OVERNIGHT,
            provenance=rf0.PROVENANCE,
        ))
    for identity, priority, *rank in scenario.basket:
        workspace.put_item(session, trip.trip_id, rf0.OWNER, identity, BasketItemWrite(
            expected_revision=trip.basket_revision, priority=priority, rank=rank[0] if rank else None,
        ))
    workspace.confirm_interests(session, trip.trip_id, rf0.OWNER, trip.basket_revision)
    return jobs.create_job(session, trip.trip_id, rf0.OWNER, CreateJob(kind="initial", idempotency_key="initial"))[0]


def solve_variant(problem, variant):
    problem = problem.model_copy(update={"budget": Budget(workers=1, max_seconds=120)})
    policy = replace(scoring.POLICY, **({"meal_rank_step_min": 0} if "C" in variant else {}),
                     **({"in_park_meal_penalty_min": 0} if "D" in variant else {}))
    if "B" not in variant:
        with patch.object(scoring, "POLICY", policy):
            return solve(problem)
    stage_names = scoring.Stages.stage_names
    pattern_solution = scoring.pattern_solution

    def stage_names_without_repeats(stages):
        return [name for name in stage_names(stages) if name not in REPEAT_LAYERS]

    def pattern_without_repeats(stages):
        # The specialized enumeration hard-filters same-day vendors independently of stage names.
        if stages.vendor_groups:
            return None
        return pattern_solution(stages)

    with patch.object(scoring, "POLICY", policy), patch.object(scoring.Stages, "stage_names", stage_names_without_repeats), \
            patch.object(scoring, "pattern_solution", pattern_without_repeats):
        return solve(problem)


def run_job(sessions, provider, job):
    results = []

    def engine(problem):
        result = solve_variant(problem, "A")
        results.append(result)
        return result

    registry = HandlerRegistry()
    registry.register("plan", make_handler(provider=provider, engine=engine))
    if not Worker(sessions, handlers=registry).run_once(job_id=job.job_id):
        raise RuntimeError("analysis_job_not_claimed")
    with sessions() as session:
        final = jobs.get_job(session, job.job_id, rf0.OWNER)
        candidate = session.scalar(select(CandidatePlan).where(
            CandidatePlan.job_id == final.job_id, CandidatePlan.variant == "default"))
        frozen = session.get(PlanningInputSnapshot, final.input_snapshot_id).fact_snapshot
        failure = {"business_result": final.business_result, "job_status": final.status, "job_error": final.error,
                   "needs": [(gap["field"], gap["reason"]) for gap in (frozen or {}).get("gaps", [])
                             if gap["requirement"] == "blocking"]}
    return candidate, frozen, results[-1] if results else None, failure


def route_metrics(days):
    counts = Counter()
    for day in days:
        estimates = [leg["estimate"] for leg in day["transfers"]]
        top = sorted((row for row in day["activities"] if not row.get("parent_activity_id")),
                     key=lambda row: (row["start"], row["end"]))
        counts["missing_legs"] += sum(leg is None for leg in estimates)
        known = [leg for leg in estimates if leg is not None]
        travel = sum(leg["minutes"] for leg in known)
        return_leg = next((leg["estimate"] for leg in day["transfers"] if leg["to_activity_id"] is None), None)
        between = sum(current["start"] - earlier["end"] for earlier, current in zip(top, top[1:]))
        outbound = next((leg["estimate"] for leg in day["transfers"] if leg["from_activity_id"] is None
                         and leg["to_activity_id"] is not None), None)
        if top and top[0]["kind"] == "rest":
            outbound = None
        idle = between - travel + (return_leg or {}).get("minutes", 0) + (outbound or {}).get("minutes", 0) if top else 0
        counts["interstop_wait_min"] += idle
        counts["travel_min"] += travel
        for leg in known:
            if leg["mode"] == "walk":
                counts["walking_min"] += leg["minutes"]
                counts["walking_m"] += leg.get("walking_m") or 0
                counts["unknown_walk_legs"] += leg.get("walking_m") is None
            elif leg["mode"] == "taxi":
                counts["taxi_wait_min"] += 5
                counts["ride_min"] += leg["minutes"] - 5
        for parent in (row for row in top if row["kind"] == "park_visit" and not row.get("park_duration_fixed")):
            children = [row for row in day["activities"] if row.get("parent_activity_id") == parent["activity_id"]]
            if children and not all(map(is_in_park_meal_row, children)):
                stay = breakdown(parent["end"] - parent["start"], parent.get("park_base_min") or scoring.POLICY.entry_overhead_min,
                                 parent.get("park_empty_min"), [row["end"] - row["start"] for row in children])
                counts["park_wait_min"] += max(0, stay.wait)
    counts["wait_min"] = counts["interstop_wait_min"] + counts["park_wait_min"] + counts["taxi_wait_min"]
    return {key: counts[key] for key in (*METRICS, "walking_min", "taxi_wait_min", "interstop_wait_min", "park_wait_min",
                                        "missing_legs", "unknown_walk_legs")}


def meal_records(frozen, result, days):
    activities = {row["activity_id"]: row for day in days for row in day["activities"]}
    meals = meal_coverage(frozen, result.schedule, result.meal_reasons)
    records = []
    for meal in meals:
        for identity in meal["activity_ids"]:
            row = activities[identity]
            dining, ranked = row.get("dining") or {}, row.get("meal_pick") or {}
            inside = is_in_park_meal_row(row)
            title = (row.get("selected_vendor") or {}).get("title") or (row.get("place") or {}).get("label") or row["title"]
            records.append({"date": meal["date"], "meal": meal["meal"], "origin": row["origin"], "activity_id": identity,
                            "start": row["start"], "end": row["end"], "vendor": None if inside else title,
                            "location": title, "vendor_id": dining.get("vendor_id"), "dish_id": dining.get("dish_id"),
                            "dish": ranked.get("dish") or (row["title"] if dining.get("dish_id") else None),
                            "rank": ranked.get("rank"), "list": ranked.get("list"), "in_park": inside})
    repeats = []
    peers = [row for row in activities.values() if row.get("dining")]
    occupied = frozen["planner_input"].get("occupied_dining", [])
    for row in records:
        if not row["vendor_id"]:
            row.update(same_vendor=None, same_dish=None, same_vendor_same_dish=None, same_day_vendor=None)
            continue
        prior = [peer["dining"] for peer in peers if peer["activity_id"] != row["activity_id"]] + occupied
        same_day = any(other["activity_id"] != row["activity_id"] and other["date"] == row["date"]
                       and other["meal"] != row["meal"] and other["vendor_id"] == row["vendor_id"] for other in records)
        same_vendor = same_day or any(peer["vendor_id"] == row["vendor_id"] for peer in prior)
        same_dish = same_pair = None
        if row["dish_id"] is not None:
            same_dish = any(peer.get("dish_id") == row["dish_id"] for peer in prior)
            same_pair = any(peer.get("dish_id") == row["dish_id"] and peer["vendor_id"] == row["vendor_id"] for peer in prior)
        row.update(same_vendor=same_vendor, same_dish=same_dish, same_vendor_same_dish=same_pair, same_day_vendor=same_day)
        if same_vendor or same_dish:
            repeats.append(row["activity_id"])
    return {"slots": meals, "selected": records, "repeated_activities": sorted(set(repeats))}


def record(frozen, result):
    data = {"status": result.status, "stop_reason": result.stop_reason,
            "stages": {row.name: row.model_dump(exclude={"name"}) for row in result.stage_report},
            "solve_seconds": result.solve_seconds, "policy_version": result.policy_version, "engine_version": result.engine_version}
    if result.schedule is None:
        return {**data, "conflict": result.conflict.model_dump(mode="json") if result.conflict else None}
    days = candidate_days(frozen, result.schedule)
    costs = candidate_costs(frozen, days)
    checked = review(frozen, result.schedule)
    return {**data, "metrics": route_metrics(days), "meals": meal_records(frozen, result, days),
            "known_cost_minor": costs["known_total_minor"], "unknown_cost_count": costs["unknown_count"],
            "confirmable": checked["confirmable"], "review_issues": checked["issues"],
            "days": [{**rf0.day_record(day), "activities": [rf0.activity_record(row) | {"title": row["title"]}
                      for row in day["activities"]], "transfers": day["transfers"]} for day in days]}


def eligible(run):
    return (run.get("stop_reason") == "optimal" and bool(run["stages"])
            and all(stage["status"] == "optimal" for stage in run["stages"].values())
            and not run["metrics"]["missing_legs"])


def differences(runs, variant):
    return {key: runs["A"]["metrics"][key] - runs[variant]["metrics"][key] for key in METRICS}


def longer(delta):
    return delta["ride_min"] > 0 or delta["walking_m"] > 0


def paired(sample):
    runs = sample["runs"]
    return not sample.get("failure") and all(key in runs and eligible(runs[key]) for key in ("A", *VARIANTS))


def quantiles(values):
    if not values:
        return "—"
    ordered = sorted(values)
    return f"{median(ordered):g} / {ordered[ceil(len(ordered) * 0.9) - 1]:g} / {ordered[-1]:g}"


def distribution(values):
    positive = [value for value in values if value > 0]
    return [len([value for value in values if value < 0]), values.count(0), len(positive),
            quantiles(values), quantiles(positive)]


def ranking_penalty(run):
    return sum((row["rank"] - 1) for row in run["meals"]["selected"] if row["rank"] is not None)


def park_meals(run):
    return sum(row["in_park"] for row in run["meals"]["selected"])


def base_score(run, variant):
    value = run["stages"]["route_cost"]["value"]
    return value - (0 if "C" in variant else 1500 * ranking_penalty(run)) - (0 if "D" in variant else 3000 * park_meals(run))


def meal_changes(normal, control):
    def keyed(run):
        slots = defaultdict(list)
        for row in run["meals"]["selected"]:
            label = f'{row["location"]}（园内，店名未知）' if row["in_park"] else row["vendor"] or "门店未知"
            if row["dish"]:
                label += f'·{row["dish"]}'
            if row["rank"] is not None:
                label += f'（第 {row["rank"]} 名）'
            slots[row["date"], row["meal"]].append(label)
        return {key: "、".join(sorted(set(labels))) for key, labels in slots.items()}

    left, right = keyed(normal), keyed(control)
    order = {meal: index for index, meal in enumerate(MEAL_LABELS)}
    return [f"{day[5:]} {MEAL_LABELS[meal]} {left.get((day, meal), '未排')} → {right.get((day, meal), '未排')}"
            for day, meal in sorted(left.keys() | right.keys(), key=lambda slot: (slot[0], order[slot[1]]))
            if left.get((day, meal)) != right.get((day, meal))]


def excluded_reason(sample):
    parts = []
    for variant in ("A", *VARIANTS):
        run = sample["runs"].get(variant)
        if run is None:
            parts.append(f"{variant} 未求解")
        elif not eligible(run):
            stages = [f'{name}={row["status"]}' for name, row in run["stages"].items() if row["status"] != "optimal"]
            detail = stages[0] if stages else (run.get("conflict") or {}).get("constraints", [])
            parts.append(f'{variant} {run["stop_reason"]}' + (f"（{detail}）" if detail else ""))
    if failure := sample.get("failure"):
        parts.append(json.dumps(failure, ensure_ascii=False, default=str).replace("|", "\\|"))
    return "；".join(parts)


def distribution_report(samples):
    samples = sorted(samples, key=lambda row: (row["pace"] is not None, int(row["identity"][1:])))
    compared = [sample for sample in samples if paired(sample)]
    if not compared:
        raise ValueError("没有四次都证得最优的行程")
    total = len(compared)
    yield f"复跑 {len(samples)} 份，只纳入 A/B/C/D 均证得 `optimal` 的 {total} 份，其中 RF0 {sum(row['pace'] is None for row in compared)} 份。"
    yield "下列三行依次为全样本的有符号中位数 / P90 / 最大值，正值表示正常版 A 多跑。"
    for variant, name in VARIANTS.items():
        deltas = [differences(sample["runs"], variant) for sample in compared]
        changed = sum(map(longer, deltas))
        rides, walks = ([delta[key] for delta in deltas] for key in ("ride_min", "walking_m"))
        yield f"- {name}（{variant}）{changed}/{total}（{changed / total:.1%}）车程或步行增加。车内 {quantiles(rides)} 分钟，步行 {quantiles(walks)} 米。"

    yield "\n## 分布\n"
    yield "每个指标独立计数。同一行程可能多坐车却少走路，不能把两列人数相加。P90 取排序后的最近秩。"
    for variant, name in VARIANTS.items():
        deltas = [differences(sample["runs"], variant) for sample in compared]
        yield f"\n### {name} · A−{variant}\n"
        yield "| 指标 | 减少 | 不变 | 增加 | 全样本 中位 / P90 / 最大 | 仅正增量 中位 / P90 / 最大 |"
        yield "| --- | ---: | ---: | ---: | ---: | ---: |"
        for metric, label in METRICS.items():
            data = distribution([delta[metric] for delta in deltas])
            yield f"| {label} | " + " | ".join(map(str, data)) + " |"
        ride_15 = sum(delta["ride_min"] >= 15 for delta in deltas)
        transfer_15 = sum(delta["travel_min"] >= 15 for delta in deltas)
        score_ties = sum(longer(delta) and base_score(sample["runs"]["A"], "A") == base_score(sample["runs"][variant], variant)
                         for sample, delta in zip(compared, deltas))
        yield f"\n车内增加至少 15 分钟 {ride_15} 份，转场增加至少 15 分钟 {transfer_15} 份。车程或步行增加的样本中，去掉两项罚分后基础路程同分 {score_ties} 份。"

    yield "\n## ≥15 分钟案例\n"
    yield "车内或市内转场任一增加至少 15 分钟即列入。换餐按正常 A → 对照列出，差值是全行程，不把整个差值归给某一条饭店腿。"
    yield "\n| 对照 | 行程／篮子 | A → 对照的餐次变化 | 车内 / 转场 / 等候分钟 / 步行米 A−对照 |"
    yield "| --- | --- | --- | ---: |"
    count = 0
    for variant, name in VARIANTS.items():
        for sample in compared:
            runs = sample["runs"]
            delta = differences(runs, variant)
            if max(delta["ride_min"], delta["travel_min"]) < 15:
                continue
            count += 1
            scenario = sample["scenario"]
            dates = f'{scenario["first"]} 至 {scenario["last"]}' if scenario["last"] else scenario["first"]
            basket = "、".join(sample["titles"])
            changes = "；".join(meal_changes(runs["A"], runs[variant])) or "餐厅与菜品不变，见原始日程差异"
            metrics = " / ".join(f"{delta[key]:+d}" for key in ("ride_min", "travel_min", "wait_min", "walking_m"))
            yield f"| {name} | {sample['identity']} {dates}／{basket} | {changes} | {metrics} |"
    if not count:
        yield "| — | 无 | — | — |"

    yield "\n## 交叉效应\n"
    yield "对至少两项单独去除时车程或步行变短的样本，追加一组同时关闭对应偏好的对照。直接用 A−联合组，不相加单项差值。"
    yield "\n| 行程 | 同时关闭 | 车内 / 转场 / 等候分钟 / 步行米 A−联合组 |"
    yield "| --- | --- | ---: |"
    joint = [sample for sample in compared if sample["overlap"]]
    for sample in joint:
        if len(sample["overlap"]) < 2:
            continue
        runs = sample["runs"]
        if eligible(runs["joint"]):
            delta = differences(runs, "joint")
            result = " / ".join(f"{delta[key]:+d}" for key in ("ride_min", "travel_min", "wait_min", "walking_m"))
        else:
            result = f"未纳入，{runs['joint']['stop_reason']}"
        yield f"| {sample['identity']} | {'、'.join(VARIANTS[key] for key in sample['overlap'])} | {result} |"
    if not any(len(sample["overlap"]) > 1 for sample in joint):
        yield "| — | 无符合条件的交叉行程 | — |"

    yield "\n## 样本覆盖与排除\n"
    yield "| 分组 | 全量 | 成对最优 |"
    yield "| --- | ---: | ---: |"
    for label, criterion in [("RF0 固定场景", lambda row: row["pace"] is None),
                             ("真实资料生成", lambda row: row["pace"] is not None)]:
        group = [sample for sample in samples if criterion(sample)]
        yield f"| {label} | {len(group)} | {sum(map(paired, group))} |"
    random_samples = [sample for sample in samples if sample["pace"] is not None]
    for length in (1, 2, 3):
        group = [sample for sample in random_samples if len(Sample(sample["identity"], rf0.Scenario(**sample["scenario"])).dates()) == length]
        yield f"| 生成 · {length} 天 | {len(group)} | {sum(map(paired, group))} |"
    for variant in ("more", "balanced", "relaxed", "three", "lunch_dinner", "有园区", "无园区"):
        group = [sample for sample in random_samples if variant in (sample["pace"], sample["meal_plan"],
                                                                     "有园区" if sample["park"] else "无园区")]
        yield f"| 生成 · {variant} | {len(group)} | {sum(map(paired, group))} |"
    yield "\n| 未纳入 | 首个未证最优层、冲突或未进入求解的原因 |"
    yield "| --- | --- |"
    for sample in samples:
        if not paired(sample):
            yield f"| {sample['identity']} | {excluded_reason(sample)} |"


def walk_cache_report(samples):
    from bianliang.content.models import Place

    def point(lon, lat, coordinate_system):
        converted = gcj02_point(float(lon), float(lat), coordinate_system) if lon is not None and lat is not None else None
        return point_text(converted) if converted else None

    def location(identity):
        if identity.startswith("coordinates:"):
            _, coordinate_system, lat, lon = identity.split(":")
            return point(lon, lat, coordinate_system)
        return coordinates.get(identity)

    engine = create_engine(DATABASE)
    try:
        with Session(engine) as session:
            coordinates = {f"place:{row.place_id}": point(row.longitude, row.latitude, row.coordinate_system)
                           for row in session.scalars(select(Place))}
            rows = session.execute(select(ProviderSnapshot.params, ProviderSnapshot.data).where(
                ProviderSnapshot.provider == "amap", ProviderSnapshot.capability == "route", ProviderSnapshot.status == "ok",
                ProviderSnapshot.params["mode"].astext == "walk",
            ).order_by(ProviderSnapshot.fetched_at, ProviderSnapshot.snapshot_id))
            # 步行距离与日期无关；公共路程记录也不存日期
            cached = {(params["origin"], params["destination"]): walk["distance_m"] for params, data in rows
                      if type((walk := data.get("modes", {}).get("walk", {})).get("distance_m")) is int}
    finally:
        engine.dispose()
    walks = Counter()
    deltas = defaultdict(list)
    for sample in samples:
        if not sample["pace"] or not paired(sample):
            continue
        totals = {}
        for variant in ("A", *VARIANTS):
            estimates = [cached.get((location(edge["from_loc"]), location(edge["to_loc"])))
                         for day in sample["runs"][variant]["days"] for leg in day["transfers"]
                         if (edge := leg["estimate"]) and edge["mode"] == "walk"]
            walks.update(all=len(estimates), matched=sum(value is not None for value in estimates))
            totals[variant] = sum(estimates) if None not in estimates else None
        for variant in VARIANTS:
            if None not in (totals["A"], totals[variant]) and (totals["A"] or totals[variant]):
                deltas[variant].append(totals["A"] - totals[variant])
    yield "\n## 步行缓存交叉核对\n"
    yield (f"生成且成对最优的四组已排步行腿共 {walks['all']} 次，按相同有向坐标匹配本地路线缓存（步行距离与日期无关） "
           f"{walks['matched']} 次。不改变求解输入，未匹配的路段不以 0 补齐。")
    yield "\n| 对照 | 两边步行腿全有缓存且至少一边走路 | 差值中位 / P90 / 最大（米） |"
    yield "| --- | ---: | ---: |"
    for variant, name in VARIANTS.items():
        yield f"| {name} | {len(deltas[variant])} | {quantiles(deltas[variant])} |"


def run_sample(sessions, providers, sample, titles):
    metadata = {**asdict(sample), "titles": [titles[item[0]] for item in sample.scenario.basket]}
    provider = providers["mixed" if sample.pace else "rf0"]
    phase = "initial"
    initial = None
    try:
        with sessions.begin() as session:
            job = create_job(session, sample)
        candidate, frozen, result, failure = run_job(sessions, provider, job)
        if sample.scenario.replan and candidate is not None and candidate.status == "confirmable":
            phase = "confirm"
            initial = record(frozen, result)
            with sessions() as session:
                rf0.confirm_candidate(session, candidate)
            phase = "replan"
            with sessions.begin() as session:
                job = rf0.create_replan_job(session, candidate, sample.scenario)
            candidate, frozen, result, failure = run_job(sessions, provider, job)
    except (rf0.JobError, rf0.WorkspaceError, rf0.RequirementError, rf0.ItineraryError) as error:
        return {**metadata, "phase": phase, "failure": getattr(error, "body", {"detail": str(error)}), "runs": {}}
    if result is None or (sample.scenario.replan and phase != "replan"):
        return {**metadata, "phase": phase, "failure": failure, "runs": {"A": record(frozen, result)} if result else {}}
    problem = PlannerInput.model_validate(frozen["planner_input"])
    runs = {"A": record(frozen, result)}
    for variant in VARIANTS:
        runs[variant] = record(frozen, solve_variant(problem, variant))
    overlap = []
    if all(map(eligible, runs.values())):
        overlap = [variant for variant in VARIANTS if longer(differences(runs, variant))]
        if len(overlap) > 1:
            runs["joint"] = record(frozen, solve_variant(problem, "".join(overlap)))
    return {**metadata, "phase": phase, "initial": initial, "overlap": overlap, "runs": runs}


def initialize_worker():
    global sessions, providers, titles
    engine = create_engine(DATABASE, connect_args={"options": "-c timezone=Asia/Shanghai"})
    sessions = sessionmaker(engine, expire_on_commit=False)
    from bianliang.content.models import CatalogItem

    with sessions() as session:
        providers = {"rf0": rf0.DistanceTransfers(session), "mixed": MixedTransfers(session)}
        titles = dict(session.execute(select(CatalogItem.item_id, CatalogItem.title)).all())


def worker(sample):
    return run_sample(sessions, providers, sample, titles)


def load_samples():
    engine = create_engine(DATABASE, connect_args={"options": "-c timezone=Asia/Shanghai"})
    try:
        with sessionmaker(engine)() as session:
            facts = Facts(load_facts(session))
        return [*(Sample(identity, scenario) for identity, scenario in rf0.SCENARIOS.items()), *generated(facts)]
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="P2 离线餐饮偏好对照")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--only", help="逗号分隔场景编号")
    parser.add_argument("--output", type=Path, default=OUTPUT / "runs.jsonl")
    parser.add_argument("--summarize", type=Path, help="读取结果 JSONL，输出配对统计 Markdown，不连接数据库")
    parser.add_argument("--check-walk-cache", action="store_true", help="汇总时用副本中同日步行缓存交叉核对")
    args = parser.parse_args()
    if args.summarize:
        samples = [json.loads(line) for line in args.summarize.read_text(encoding="utf-8").splitlines()]
        print("\n".join(distribution_report(samples)))
        if args.check_walk_cache:
            print("\n".join(walk_cache_report(samples)))
        return
    samples = load_samples()
    if args.only:
        selected = set(args.only.split(","))
        samples = [sample for sample in samples if sample.identity in selected]
        if selected != {sample.identity for sample in samples}:
            parser.error("场景编号不存在")
    if args.workers < 1:
        parser.error("workers 必须大于零")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output, ProcessPoolExecutor(
            args.workers, initializer=initialize_worker) as pool:
        futures = {pool.submit(worker, sample): sample.identity for sample in samples}
        for future in as_completed(futures):
            row = future.result()
            output.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            output.flush()
            runs = row["runs"]
            print(futures[future], {key: run["stop_reason"] for key, run in runs.items()},
                  row.get("failure", ""), flush=True)


if __name__ == "__main__":
    main()
