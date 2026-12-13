"""规划核心锁：用一组固定输入录下“怎么排”的结果，核心代码改动后必须逐项一致。

总纲 docs/PLANNING_RULES.md 第 0 节。只做加速或重构时，这里的结果不应改变。
结果变了说明“怎么排”变了：先改总纲并经用户同意，再用

    CORE_LOCK_APPROVAL="2026-11-27 用户同意：<改了什么>" python scripts/core_lock.py --write

重录。没有 CORE_LOCK_APPROVAL 时拒绝写入。
"""
import argparse
import json
import os
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bianliang.content.show_schedule import SHOW_KIND, sessions_on
from bianliang.planning.availability import session_window
from bianliang.planning.facts import Facts
from bianliang.planner import money  # noqa: E402
from bianliang.planner.contract import PlannerInput  # noqa: E402
from bianliang.planner.policy import MEAL_SUGGESTIONS, PACE_LIMIT, POLICY, POLICY_VERSION  # noqa: E402
from bianliang.planner.solver import solve  # noqa: E402
from bianliang.planning import tradeoff_summary  # noqa: E402
from bianliang.planning.prepare import prepare  # noqa: E402
from bianliang.planning.transfers import FixtureTransferProvider  # noqa: E402
from bianliang.planning.tradeoffs import optional_tradeoffs  # noqa: E402
from scripts.s29_compare import CONTROLS, make_case, overlap_case  # noqa: E402
from scripts.s32_cases import meal_alt_snapshot  # noqa: E402

GOLDEN = Path(__file__).resolve().parents[1] / "tests" / "golden" / "planning_core_lock.json"
PLAIN_CASES = 200
MONEY_CASES = (0, 1, 3, 5, 7, 9, 15, 30, 51)
# 总纲第 5 节的层序。rank:<item> 可以有多个，ties 在最后。
LAYER_ORDER = ("stated_preferences", "meal_count", "pace_cost", "rank:*", "unranked_count", "alternatives", "afternoon_rest",
               "interest_day_coverage", "heavy_meal_repeats", "avoid_duplicate_meals", "light_meal_repeats",
               "route_cost", "session_delays", "known_cost", "park_meal_arrivals", "rest_pieces")


def layer_position(name):
    return LAYER_ORDER.index("rank:*" if name.startswith("rank:") else name)


def normal(value):
    return json.loads(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))


def rules():
    return normal({"policy_version": POLICY_VERSION, "policy": asdict(POLICY), "pace_limit": PACE_LIMIT,
                   "meal_suggestions": MEAL_SUGGESTIONS, "layer_order": list(LAYER_ORDER),
                   "money_min_saving_minor": tradeoff_summary._MIN_SAVING_MINOR})


def outcome(result):
    return {
        "status": result.status,
        "stages": [[row.name, row.value, row.status] for row in result.stage_report],
        "schedule": [[row.activity_id, str(row.date), row.start, row.end] for row in result.schedule or []],
        "interest_reasons": result.interest_reasons,
        "meal_reasons": result.meal_reasons,
        "conflict": sorted(result.conflict.constraints) if result.conflict else None,
    }


def money_choices(problem):
    choices = {}
    for leg in problem.transfers:
        fast = {**leg.model_dump(mode="json"), "full_price_minor": leg.known_cost_minor}
        slow = {**fast, "mode": "walk", "minutes": leg.minutes + 8, "known_cost_minor": 0, "full_price_minor": 0}
        choices.setdefault(leg.date, {})[leg.from_loc, leg.to_loc] = [fast, slow]
    return choices


def regular_show_case(number):
    day = date(2026, 11, 27)
    rule = dict(regular_rule_id="weekly", program_id="show", valid_from=str(day), weekdays=[5],
                starts_time="19:00", duration_min=30, source_id="source", stage_place_id="park")
    daily = dict(session_id="daily", program_id="show", business_date=str(day),
                 starts_at=f"{day}T20:00:00+08:00", ends_at=f"{day}T20:30:00+08:00")
    if number == 3:
        daily.update(business_status="cancelled", starts_at=None, ends_at=None)
    closure = dict(rule_id="closure", place_id="park", business_date=str(day), closed=True)
    facts = Facts({SHOW_KIND: {"weekly": rule}, "program": {"show": {"place_id": "park"}},
                   "place": {"park": {"place_id": "park", "name": "Park", "place_type": "scenic"}},
                   "opening_rule": {"closure": closure} if number == 4 else {},
                   "session": {"daily": daily} if number in (2, 3) else {}, "source": {"source": {}},
                   "evidence": {key: dict(object_type=kind, object_id=key, source_id="source")
                                for key, kind in (("daily", "session"), ("closure", "opening_rule"))}})
    point = dict(loc_id="park", place_id="park", label="Park")
    activities = []
    for row in sessions_on(facts, "show", day)[0]:
        if window := session_window(facts, row, day):
            start, end = window
            activities.append(dict(activity_id=row["session_id"], kind="session", item_id="show", origin="basket",
                                   satisfies_items=["show"], loc_id="park", earliest_start=start, latest_end=end,
                                   fixed_start=start, fixed_end=end, duration_min=end-start))
    return PlannerInput(input_snapshot_id=f"regular_show:{number}", policy_version=POLICY_VERSION,
                        day=dict(date=day, start=point, end=point, window_start=540, window_end=1320),
                        interests=[dict(item_id="show", item_type="program", group="play", priority="must")],
                        activities=activities, transfers=[], participating_groups=["play"], budget=dict(workers=1, max_seconds=POLICY.max_seconds))


def in_park_price_case(index):
    day = date(2026, 11, 28)
    item_id = "place:park"
    point = {"place_id": "park", "label": "Park"}
    values = {"dates": {"start_date": str(day), "end_date": str(day)}, "start_point": point, "end_point": point,
              "party": {"size": 2, "breakdown": None}, "meal_authorizations": {
                  "meals": [{"date": str(day), "meal": "lunch"}], "snack_substitutions": []}}
    document = {key: {"state": "value", "value": value} for key, value in values.items()}
    document["budget"] = {"state": "unlimited", "value": None}
    entries = [{"item_id": item_id, "interest_group": "play", "priority": "must"}]
    facts = {"place": {"park": {"place_id": "park", "name": "Park", "place_type": "theme_park",
                                "suggested_stay_min": 240, "longitude": None, "latitude": None,
                                "coordinate_system": "unknown"}},
             "catalog": {item_id: {"item_type": "place", "title": "Park", "place_id": "park",
                                   "publish_status": "published"}},
             "opening_rule": {"open": {"rule_id": "open", "place_id": "park", "business_date": str(day),
                                        "opens_at": f"{day}T09:00:00+08:00", "closes_at": f"{day}T18:00:00+08:00"}},
             "source": {"fixture": {"revision": 1}}, "evidence": {}, "price_rule": {}, "facility": {}}
    facts["evidence"]["open"] = {"object_type": "opening_rule", "object_id": "open", "source_id": "fixture",
                                 "field": None, "note": None}
    for identity, name, amount in (("food-a", "东京食坊", 3000), ("food-b", "孙羊正店", 6100)):
        facts["facility"][identity] = {"facility_id": identity, "place_id": "park", "name": name, "category": "food"}
        if index == 0:
            rule_id = f"price:{identity}"
            facts["price_rule"][rule_id] = {"price_rule_id": rule_id, "object_type": "facility", "object_id": identity,
                                            "amount_minor": amount, "currency": "CNY", "unit": "person"}
            facts["evidence"][rule_id] = {**facts["evidence"]["open"], "object_type": "price_rule", "object_id": rule_id}
    snapshot = prepare(f"in_park_price:{index}", entries, document, ["play"], day, facts, FixtureTransferProvider())
    return PlannerInput.model_validate(snapshot["planner_input"])


def cases():
    for index in range(PLAIN_CASES):
        yield f"plain:{index}", make_case(index), False
    for offset, control in enumerate(CONTROLS, 1):
        yield f"control:{control}", make_case(1000 + offset, control), False
    for index in MONEY_CASES:
        yield f"money:{index}", make_case(index), True
    for index in range(4):
        yield f"overlap:{index}", overlap_case(index), False
    for index in range(2):
        yield f"in_park_price:{index}", in_park_price_case(index), False
    for number in range(1, 5):
        yield f"regular_show:{number}", regular_show_case(number), False
    for index in range(4):
        snapshot = meal_alt_snapshot(index)
        yield f"meal_alt:{index}", PlannerInput.model_validate(snapshot['planner_input']), False


def run_case(problem, with_money):
    primary = solve(problem)
    row = outcome(primary)
    park_meals = {activity.activity_id: {"cost": activity.cost.model_dump(), "note": activity.meal_note}
                  for activity in problem.activities if activity.is_in_park_meal()}
    if park_meals:
        row["in_park_meals"] = park_meals
    if problem.input_snapshot_id.startswith('meal_alt:'):
        snapshot = meal_alt_snapshot(int(problem.input_snapshot_id.split(':')[1]))
        options = optional_tradeoffs(snapshot, problem, primary) if primary.status == 'feasible' else {}
        row['tradeoff_options'] = [{'kind': kind, 'summary': summaries[0], 'alternative': outcome(alternative),
                                    'meal_assignments': {slot.activity_id: slot.meal_need_id for slot in alternative.schedule}}
                                   for kind, (alternative, _, _, summaries) in options.items()]
    if problem.input_snapshot_id.startswith("overlap:"):
        row["meal_assignments"] = {entry.activity_id: entry.meal_need_id for entry in primary.schedule or []}
    if with_money and primary.status == "feasible":
        found = money.money_solution(problem, primary, money_choices(problem), None, budget_seconds=12)
        row["money"] = outcome(found[0]) if found else None
    return normal(row)


def record():
    return {"rules": rules(), "cases": {name: run_case(problem, with_money) for name, problem, with_money in cases()}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    current = record()
    if not args.write:
        golden = json.loads(GOLDEN.read_text())
        changed = [name for name, row in current["cases"].items() if golden["cases"].get(name) != row]
        print(json.dumps({"rules_changed": golden["rules"] != current["rules"], "cases_changed": changed},
                         ensure_ascii=False, indent=1))
        return
    approval = os.environ.get("CORE_LOCK_APPROVAL", "").strip()
    if not approval:
        sys.exit("拒绝重录：需要 CORE_LOCK_APPROVAL=\"日期 用户同意：改了什么\"（总纲第 0 节）")
    history = json.loads(GOLDEN.read_text()).get("approvals", []) if GOLDEN.exists() else []
    current["approvals"] = [*history, {"date": str(date.today()), "note": approval}]
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN.write_text(json.dumps(current, ensure_ascii=False, indent=1, sort_keys=True, default=str) + "\n")
    print(f"已重录 {len(current['cases'])} 份")


if __name__ == "__main__":
    main()
