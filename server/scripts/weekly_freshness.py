"""Report launch-scope catalog gaps and expiries using a read-only snapshot."""

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from bianliang.planning.availability import available_on, available_supply, has_sources, session_window, sourced_closure
from bianliang.planning.costs import ticket_candidates, ticket_coverage
from bianliang.planning.facts import Facts, load_facts
from scripts import assistant_gaps
from scripts import catalog_coverage as coverage
from scripts.catalog_files import FACT_LABELS, ROOT, ROUTE_DIR, SHANGHAI, business_date, canonical, fact_targets, load_rows, read_json, readonly, vendor_locations, write_json
from scripts.source_routes import Registry, target_key

WINDOW = {"start": "00:00", "end": "24:00"}
OBJECTS = ("place", "vendor", "food", "program")
GROUPS = {"place_opening": "景点营业", "place_admission": "景点成人票价", "place_coordinates": "景点主体坐标",
          "place_entrance": "游客入口坐标", "vendor_opening": "门店营业", "vendor_price": "门店人均",
          "vendor_coordinates": "门店坐标", "vendor_meal_with_price": "门店可执行餐段及人均",
          "food_with_supplier": "菜品供应依据", "food_with_open_supplier": "菜品营业供应店",
          "food_with_priced_meal": "菜品可执行餐段及人均", "program_with_session": "演出当日场次及起止",
          "program_admission": "另售演出成人票价", "free_time_vendor_candidate": "可在自由时段推荐的门店"}
EXPIRY_TYPES = {"price_rule": "price_rule", "opening_rule": "opening_rule",
                "regular_opening_rule": "regular_opening_rule", "supply": "food_supply", "session": "show_session",
                "regular_show_session": "regular_show_session"}


class LaunchScope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str
    include_ticketed: bool = True
    program_ids: list[str] = Field(default_factory=list)
    note: str = ""


class RouteIndex:
    def __init__(self, registry):
        self.by_target = defaultdict(list)
        for route in registry.routes:
            if route.status == "effective":
                self.by_target[target_key(route)].append(route)

    def find(self, targets, source_ids=(), *, coordinate_scope=None):
        source_ids = set(source_ids)
        routes = {route.route_id: route for target in targets for route in self.by_target[target]
                  if coordinate_scope is None or coordinate_scope in route.coordinate_scopes}
        ordered = sorted(routes.values(), key=lambda route: (not bool(source_ids.intersection(route.source_ids)),
                         route.priority, route.last_success is None, route.route_id))
        return {"route_ids": [route.route_id for route in ordered], "route_status": "existing_route" if ordered else "new_source_needed"}


def catalog_for_launch(facts, scope):
    catalog = coverage.catalog_inventory(facts)
    ticketed = set()
    rows = projection_rows(facts)
    for row in facts.rows["price_rule"].values():
        if row.get("publish_status") != "published" or row.get("is_demo") or not (row.get("amount_minor") or 0) > 0:
            continue
        for kind, object_id, fact in fact_targets("price_rule", row, rows):
            if kind == "program" and fact == "admission":
                ticketed.add(object_id)
    configured = set(scope.program_ids)
    unapplied = configured - catalog["program"].keys()
    names = {key: name for key, name in catalog["program"].items()
             if key in configured or (scope.include_ticketed and key in ticketed)}
    return {**{kind: catalog[kind] for kind in OBJECTS}, "program": names}, ticketed, sorted(unapplied)


def projection_rows(facts):
    return {**facts.rows, "show_session": facts.rows["session"], "food_supply": facts.rows["supply"]}


def target(catalog, kind, object_id, facts):
    return {"type": kind, "id": object_id, "name": catalog[kind][object_id], "fact_types": list(facts)}


def key_targets(targets):
    return {(row["type"], row["id"], fact) for row in targets for fact in row["fact_types"]}


def gap(catalog, route_index, metric, kind, object_id, fact_types, *, related=()):
    objects = [target(catalog, kind, object_id, fact_types), *related]
    scope = "entrance" if metric == "place_entrance" else None
    return {"metric": metric, "object": objects[0], "related_objects": list(related),
            **route_index.find(key_targets(objects), coordinate_scope=scope)}


def point_available(row):
    return bool(row and coverage.gcj02_point(row.get("longitude"), row.get("latitude"), row.get("coordinate_system")))


def entrance_available(facts, rows, day):
    return any(link.get("direction") in {"entry", "both"} and link.get("entrance_place_id") and available_on(link, day)
               and available_on(place := facts.get("place", link["entrance_place_id"]), day) and point_available(place)
               for link in rows)


def closure(facts, place_id, day):
    detail = coverage.place_hours(facts, place_id, day, WINDOW)
    return detail is not None and detail["reason"] == "closed"


def separate_show_prices(facts, programs, day):
    passes = ticket_coverage(facts)
    prices = {}
    sessions = defaultdict(list)
    for row in facts.find("session", business_date=day.isoformat()):
        if row["program_id"] in programs and session_window(facts, row, day):
            sessions[row["program_id"]].append(row["session_id"])
    return {key for key in programs if all(
        any(choice.price and choice.price["known"] for choice in ticket_candidates(
            facts, {"program_id": key, "session_id": session_id}, day, {"size": 1}, set(),
            coverage=passes, prices=prices)) for session_id in (sessions[key] or [None]))}


def daily_gaps(facts, catalog, route_index, entrances, ticketed, day):
    covered = coverage.covered_on(facts, catalog, day)
    gaps, closed = [], defaultdict(list)

    def add(metric, kind, object_id, *facts, related=()):
        gaps.append(gap(catalog, route_index, metric, kind, object_id, facts, related=related))

    for key in catalog["place"]:
        if key not in covered["place_opening"]:
            if closure(facts, key, day):
                closed["place"].append(key)
            else:
                add("place_opening", "place", key, "opening", "business_status")
        elif key not in covered["place_admission"]:
            add("place_admission", "place", key, "admission")
        if not point_available(facts.get("place", key)):
            add("place_coordinates", "place", key, "coordinates")
        if not entrance_available(facts, entrances[key], day):
            add("place_entrance", "place", key, "coordinates")
    for key in catalog["vendor"]:
        place_id = facts.get("vendor", key)["place_id"]
        closed_today = sourced_closure(facts, "vendor", key, day) or closure(facts, place_id, day)
        if closed_today:
            closed["vendor"].append(key)
        elif key not in covered["vendor_opening"]:
            add("vendor_opening", "vendor", key, "opening", "business_status")
        if key not in covered["vendor_price"]:
            add("vendor_price", "vendor", key, "per_capita")
        if not point_available(facts.get("place", place_id)):
            add("vendor_coordinates", "vendor", key, "coordinates")
        if key not in covered["vendor_meal_with_price"] and not closed_today:
            add("vendor_meal_with_price", "vendor", key, "opening", "per_capita", "business_status")
        if key not in covered["free_time_vendor_candidate"] and not closed_today:
            add("free_time_vendor_candidate", "vendor", key, "opening", "per_capita", "business_status")

    suppliers = defaultdict(set)
    for row in facts.rows["supply"].values():
        if row["food_id"] in covered["food_with_supplier"] and row["vendor_id"] in catalog["vendor"] and available_supply(facts, row, day):
            suppliers[row["food_id"]].add(row["vendor_id"])
    for key in catalog["food"]:
        if key not in covered["food_with_supplier"]:
            add("food_with_supplier", "food", key, "supply")
            continue
        available = suppliers[key] & covered["vendor_opening"] - set(closed["vendor"])
        if not available:
            related = [target(catalog, "vendor", vendor, ("opening", "business_status")) for vendor in sorted(suppliers[key])]
            add("food_with_open_supplier", "food", key, "supply", related=related)
        if key not in covered["food_with_priced_meal"]:
            related = [target(catalog, "vendor", vendor, ("opening", "per_capita")) for vendor in sorted(suppliers[key])]
            add("food_with_priced_meal", "food", key, "supply", related=related)

    for key in catalog["program"].keys() - covered["program_with_session"]:
        dated = [row for row in facts.find("session", program_id=key, business_date=day.isoformat())
                 if row.get("business_status") in {"cancelled", "closed"}]
        if any(sourced_closure(facts, "session", row["session_id"], day) for row in dated):
            closed["program"].append(key)
        else:
            add("program_with_session", "program", key, "session", "regular_session")
    separate = ticketed & catalog["program"].keys() - set(closed["program"])
    known_prices = separate_show_prices(facts, separate, day)
    for key in separate - known_prices:
        add("program_admission", "program", key, "admission")
    return {"coverage": {metric: len(ids) for metric, ids in covered.items()}, "confirmed_closed": {
        key: sorted(ids) for key, ids in sorted(closed.items()) if ids},
        "gaps": sorted(gaps, key=lambda item: (item["metric"], item["object"]["id"]))}


def expiring(facts, catalog, route_index, start, end, due_by):
    rows = projection_rows(facts)
    vendors = vendor_locations(rows)
    sources = defaultdict(set)
    for evidence in facts.rows["evidence"].values():
        if evidence.get("publish_status") == "published":
            sources[canonical(evidence["object_type"]), evidence["object_id"]].add(evidence["source_id"])
    result = []
    for bucket, kind in EXPIRY_TYPES.items():
        for key, row in rows.get(bucket, {}).items():
            if row.get("publish_status") != "published" or row.get("is_demo"):
                continue
            limits = {field: row[field] for field in ("effective_to", "valid_to") if business_date(row.get(field))}
            if not limits:
                continue
            deadline = min(business_date(value) for value in limits.values())
            if not start <= deadline <= end:
                continue
            groups = defaultdict(set)
            for object_type, object_id, fact in fact_targets(kind, row, rows, place_vendors=vendors):
                if kind == "price_rule" and (object_type, fact) == ("place", "admission"):
                    continue
                if object_id in catalog[object_type]:
                    groups[object_type, object_id].add(fact)
            targets = [target(catalog, *item, sorted(types)) for item, types in sorted(groups.items())]
            if targets:
                result.append({"record_type": kind, "record_id": key, "objects": targets, "valid_until": deadline.isoformat(),
                               "limits": limits, "due_within_14_days": deadline <= due_by,
                               "planning_status": row.get("planning_status"),
                               **route_index.find(key_targets(targets), sources[kind, key])})
    return sorted(result, key=lambda row: (row["valid_until"], row["record_type"], row["record_id"]))


def tally(items):
    total = len(items)
    routed = sum(bool(row["route_ids"]) for row in items)
    return {"total": total, "existing_route": routed, "new_source_needed": total - routed}


def add_assistant_gaps(report, visitor):
    report["assistant_gaps"] = visitor
    for row in visitor["data_gap"]:
        fact_types = sorted({item["fact_type"] for item in row["evidence"] if item["fact_type"]})
        dates = sorted({item["date"] for item in row["evidence"] if item["date"]})
        objects = [{**item, "fact_types": fact_types} for item in row["objects"]]
        report["gap_tasks"].append({
            "metric": "visitor_question", "source": "visitor_question", "count": row["count"], "dates": dates,
            "object": objects[0] if objects else {"type": None, "id": None, "name": row["keyword"], "fact_types": fact_types},
            "related_objects": objects[1:], "route_ids": row["route_ids"], "route_status": row["route_status"],
        })
    report["summary"]["gap_tasks"] = tally(report["gap_tasks"])


def weekly_report(facts, entrances, scope, registry, as_of, *, days=30):
    if days < 1:
        raise ValueError("报告至少覆盖一天")
    catalog, ticketed, unmatched = catalog_for_launch(facts, scope)
    route_index = RouteIndex(registry)
    end, due_by = as_of + timedelta(days=days), min(as_of + timedelta(days=14), as_of + timedelta(days=days))
    entrances_by_place = defaultdict(list)
    for link in entrances.values():
        entrances_by_place[link["place_id"]].append(link)
    dates = {(day := as_of + timedelta(days=offset)).isoformat():
             daily_gaps(facts, catalog, route_index, entrances_by_place, ticketed, day) for offset in range(days + 1)}
    expires = expiring(facts, catalog, route_index, as_of, end, due_by)
    tasks = {}
    for day, summary in dates.items():
        for row in summary["gaps"]:
            obj = row["object"]
            key = row["metric"], obj["id"], tuple(related["id"] for related in row["related_objects"])
            tasks.setdefault(key, {**row, "dates": []})["dates"].append(day)
    gap_tasks = sorted(tasks.values(), key=lambda item: (item["metric"], item["object"]["id"], item["dates"][0]))
    due = [row for row in expires if row["due_within_14_days"]]
    return {"schema_version": 1, "as_of": as_of.isoformat(), "through": end.isoformat(), "due_through": due_by.isoformat(),
            "scope": {"status": scope.status, "note": scope.note, "catalog": catalog,
                      "ticketed_program_ids": sorted(ticketed & catalog["program"].keys()), "unmatched_program_ids": unmatched},
            "summary": {"expiry_window": tally(expires), "due_within_14_days": tally(due), "gap_tasks": tally(gap_tasks)},
            "dates": dates, "gap_tasks": gap_tasks, "expiries": expires}


def md(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def markdown(report):
    summary, scope = report["summary"], report["scope"]
    expiry, due, gaps = (summary[key] for key in ("expiry_window", "due_within_14_days", "gap_tasks"))
    counts = "、".join(f"{name} {len(scope['catalog'][kind])}" for kind, name in zip(OBJECTS, ("景点", "门店", "菜品", "演出")))
    lines = [f"# 每周资料覆盖与保鲜 · {report['as_of']}", "", "## 结论", "",
             f"- 覆盖 {report['as_of']} 至 {report['through']}（含起止日）。首发检查范围：{counts}。{scope['note']}",
             f"- 未来 30 天到期 {expiry['total']} 项，已有有效路线 {expiry['existing_route']} 项，需要新找来源 {expiry['new_source_needed']} 项。",
             f"- 截至 {report['due_through']} 的近 14 天优先复查 {due['total']} 项，已有有效路线 {due['existing_route']} 项，需要新找来源 {due['new_source_needed']} 项。",
             f"- 按对象和缺口类别归并为 {gaps['total']} 个待办，已有有效路线 {gaps['existing_route']} 个，需要新找来源 {gaps['new_source_needed']} 个。",
             "- 景点入园票不列入到期复查，仍检查逐日成人票价缺口。路线不代表当前日期有证据。缺资料不等于停业、停演或免费。", ""]
    if scope["unmatched_program_ids"]:
        lines.extend([f"未对上已发布目录的演出编号：{', '.join(scope['unmatched_program_ids'])}。", ""])
    lines.extend(["## 按日缺口", "", "同一组的日期使用同一份缺口名单。另售演出才检查演出票价，主体点不代替游客入口。", "",
                  "| 日期 | 缺口组 | 逐日缺口数 | 有证据的停业或停演 |", "| --- | --- | ---: | --- |"])
    groups = {}
    for day, data in report["dates"].items():
        key = tuple((item["metric"], item["object"]["id"], tuple(item["route_ids"])) for item in data["gaps"])
        number, rows = groups.setdefault(key, (len(groups) + 1, data["gaps"]))
        closed = [scope["catalog"][kind][object_id] for kind, ids in data["confirmed_closed"].items() for object_id in ids]
        lines.append(f"| {day} | {number} | {len(rows)} | {md('、'.join(closed) or '—')} |")
    for number, rows in groups.values():
        lines.extend(["", f"### 缺口组 {number}", ""])
        by_metric = defaultdict(list)
        for row in rows:
            name = row["object"]["name"]
            by_metric[row["metric"]].append(f"{name}（需找来源）" if not row["route_ids"] else name)
        lines.extend(f"- {GROUPS[metric]}：{'、'.join(names)}" for metric, names in by_metric.items())
        if not rows:
            lines.append("无。")
    lines.extend(["", "## 近 14 天到期待办", ""])
    if due["total"]:
        lines.extend(["| 日期 | 对象及事实 | 记录编号 | 首选复查路线 |", "| --- | --- | --- | --- |"])
    for row in report["expiries"]:
        if not row["due_within_14_days"]:
            continue
        names = "、".join(item["name"] + "（" + "、".join(FACT_LABELS[fact] for fact in item["fact_types"]) + "）" for item in row["objects"])
        route = f"`{row['route_ids'][0]}`" if row["route_ids"] else "需要新找来源"
        lines.append(f"| {row['valid_until']} | {md(names)} | `{row['record_id']}` | {route} |")
    if not due["total"]:
        lines.append("无。")
    lines.extend(["", "全部到期项、逐日对象编号、候选路线及去重待办见同名 JSON。", ""])
    if "assistant_gaps" in report:
        lines.extend(["", assistant_gaps.markdown(report["assistant_gaps"])])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="bianliang_demo")
    parser.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(SHANGHAI).date())
    parser.add_argument("--days", type=int, default=7, help="Number of days of visitor questions preceding the report date")
    parser.add_argument("--routes", type=Path, default=ROUTE_DIR / "routes.json")
    parser.add_argument("--scope", type=Path, default=ROUTE_DIR / "launch_scope.json")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "out/freshness")
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days must be positive")
    scope = LaunchScope.model_validate(read_json(args.scope))
    registry = Registry.model_validate(read_json(args.routes))
    with readonly(args.database) as session:
        facts = Facts(load_facts(session))
        entrances = load_rows(session, ("place_entrance",))["place_entrance"]
        visitor = assistant_gaps.analyze(session, RouteIndex(registry), args.as_of, days=args.days)
    report = weekly_report(facts, entrances, scope, registry, args.as_of)
    add_assistant_gaps(report, visitor)
    stem = args.output_dir / args.as_of.isoformat()
    write_json(stem.with_suffix(".json"), report)
    text = markdown(report)
    stem.with_suffix(".md").write_text(text, encoding="utf-8")
    print(text.split("## 按日缺口", 1)[0].rstrip())


if __name__ == "__main__":
    main()
