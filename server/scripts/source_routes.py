"""Build or refresh the offline source-route registry without fetching any URL."""

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from scripts.catalog_files import (
    FACT_LABELS, FIELD_FACTS, PATCHES, ROUTE_DIR, SHANGHAI, bundle_records, business_date, canonical,
    fact_targets, load_rows, public_url, read_json, readonly, vendor_locations, write_json,
)

Fact = Literal["opening", "admission", "per_capita", "supply", "session", "regular_session", "coordinates", "business_status"]
Channel = Literal["official", "government", "ticket_platform", "map_review", "guide", "other"]
PRIORITIES = {key: rank for rank, key in enumerate(Channel.__args__, 1)}
OUTCOMES = {"success", "failure"}
FACT_GUIDANCE = {
    "opening": ("营业时间 / 开放时间 / 最后入场", "星期、日期、营业分段、末入", "来源注明的适用时段", "实时营业或未标注日期的节假日安排", "monthly"),
    "admission": ("成人 / 全价 / 门票 / 售票", "日期、票种、适用人群、币种、金额分", "对应日期和票种的渠道报价或明确免费", "其它日期、所有票种或实际成交价", "monthly"),
    "per_capita": ("人均 / 消费", "门店、人均金额分、币种、观测日期", "该分店的平台人均参考", "单菜售价、实际账单或所有分店价格", "monthly"),
    "supply": ("菜单 / 招牌菜 / 菜品名称", "菜品、具体门店、菜单或供应原文", "所注明门店与菜品的供应依据", "当日一定有货或同品牌其它店供应", "monthly"),
    "session": ("节目单 / 开演 / 停演 / 当日日期", "营业日、舞台、开始和结束或时长", "来源明确适用的逐日场次", "套用其它日期或把售票时间当开演时间", "weekly"),
    "regular_session": ("演出时间表 / 每周 / 每日", "星期、舞台、开演、时长、适用期", "来源明示的常规演出时间", "临时停演、逐日确认或未给出的时长", "weekly"),
    "coordinates": ("游客入口 / POI / location", "经纬度、坐标系、点位身份", "来源所标出的坐标和点位身份", "把主体点或公司地址当游客入口或实测导航", "quarterly"),
    "business_status": ("闭馆 / 停业 / 恢复营业 / 公告", "对象、状态、适用日期", "来源明示的状态和适用日期", "把查不到、登录墙或空页当停业", "monthly"),
}


class RegistryModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ObjectRef(RegistryModel):
    type: Literal["place", "vendor", "food", "program"]
    id: str
    name: str | None


class Extraction(RegistryModel):
    keywords: str
    selector: str | None
    json_path: str | None
    format: str


class Observation(RegistryModel):
    date: date | None
    observed_at: str | None
    outcome: Literal["success", "failure"]
    result: str
    reason: str | None
    source_id: str | None
    evidence: str


class Route(RegistryModel):
    route_id: str
    object: ObjectRef
    fact_type: Fact
    channel: Channel
    address: str
    extraction: Extraction
    proves: str
    does_not_prove: str
    review: Literal["weekly", "monthly", "quarterly"]
    check_before_holidays: bool
    last_success: Observation | None
    last_failure: Observation | None
    consecutive_failures: int = Field(ge=0)
    status: Literal["effective", "inactive"]
    backup_route_ids: list[str]
    related_route_ids: list[str]
    priority: int = Field(ge=1, le=6)
    first_bundle: str | None
    source_ids: list[str]
    observations: list[Observation]
    needs_review: bool
    coordinate_scopes: list[Literal["point", "entrance"]] = Field(default_factory=list)


class UnboundFailure(RegistryModel):
    address: str | None
    bundle: str
    observation: Observation


class Registry(RegistryModel):
    schema_version: Literal[1] = 1
    routes: list[Route] = Field(default_factory=list)
    unbound_failures: list[UnboundFailure] = Field(default_factory=list)


def classify(source, address):
    site = urlsplit(address).hostname or ""
    kind = source.get("source_type")
    publisher = source.get("publisher") or ""
    if kind in {"official", "official_website", "operator"}:
        return "official"
    if kind == "government" or site.endswith(".gov.cn") or re.search("文旅局|文旅厅|人民政府", publisher):
        return "government"
    if (kind in {"map", "map_api", "map_service", "amap", "travel_review"}
            or any(domain in site for domain in ("amap.com", "map.baidu.com", "dianping.com", "xiaohongshu.com", "maps.apple.com"))):
        return "map_review"
    if (kind in {"travel_platform", "platform_listing"}
            or any(domain in site for domain in ("ctrip.com", "qunar.com", "ly.com", "trip.com", "meituan.com", "fliggy.com"))):
        return "ticket_platform"
    return "guide" if kind in {"public_web", "news_article", "directory"} or "bendibao.com" in site else "other"


def default_route(target, address, source, bundle, name):
    kind, object_id, fact = target
    keywords, form, proves, limits, review = FACT_GUIDANCE[fact]
    key = json.dumps([kind, object_id, fact, address], ensure_ascii=False)
    channel = classify(source, address)
    return Route(route_id="route_" + hashlib.sha256(key.encode()).hexdigest()[:20],
                 object=ObjectRef(type=kind, id=object_id, name=name), fact_type=fact,
                 channel=channel, address=address,
                 extraction=Extraction(keywords=keywords, selector=None, json_path=None, format=form),
                 proves=proves, does_not_prove=limits, review=review, check_before_holidays=True,
                 last_success=None, last_failure=None, consecutive_failures=0, status="effective",
                 backup_route_ids=[], related_route_ids=[], priority=PRIORITIES[channel], first_bundle=bundle,
                 source_ids=[], observations=[], needs_review=True)


def target_key(route):
    return route.object.type, route.object.id, route.fact_type


def observation(outcome, evidence, *, when=None, source_id=None, result=None, reason=None):
    return Observation(date=business_date(when), observed_at=str(when) if business_date(when) else None,
                       outcome=outcome, result=result or ("已有字段或事实来源引用" if outcome == "success" else "未取得所需证据"),
                       reason=reason, evidence=evidence, source_id=source_id)


def observation_order(item):
    stable = item.outcome == "success", item.evidence, item.source_id or "", item.reason or "", item.result
    if item.observed_at:
        instant = datetime.fromisoformat(item.observed_at)
        return instant.replace(tzinfo=instant.tzinfo or SHANGHAI).timestamp(), *stable
    return float("-inf"), *stable


def attempt_key(item):
    if item.outcome == "success" and item.source_id:
        return item.outcome, item.source_id, item.date
    return item.outcome, item.observed_at, item.evidence, item.reason


def finalize(registry):
    by_target, by_address = defaultdict(list), defaultdict(list)
    for route in registry.routes:
        route.observations = sorted({attempt_key(item): item for item in reversed(route.observations)}.values(), key=observation_order)
        route.last_success = next((item for item in reversed(route.observations) if item.outcome == "success"), None)
        route.last_failure = next((item for item in reversed(route.observations) if item.outcome == "failure"), None)
        failures = 0
        for item in reversed(route.observations):
            if item.outcome == "success":
                break
            failures += item.date is not None
        route.consecutive_failures = failures
        route.status = "inactive" if failures >= 3 else "effective"
        route.source_ids = sorted(set(route.source_ids))
        by_target[target_key(route)].append(route)
        by_address[route.address].append(route)
    for route in registry.routes:
        alternatives = sorted((other for other in by_target[target_key(route)] if other.route_id != route.route_id
                               and other.status == "effective"), key=lambda item: (item.priority, item.last_success is None, item.route_id))
        route.backup_route_ids = [other.route_id for other in alternatives]
        route.related_route_ids = sorted(other.route_id for other in by_address[route.address]
                                         if target_key(other)[:2] != target_key(route)[:2])
    registry.routes.sort(key=lambda item: (*target_key(item), item.priority, item.route_id))
    registry.unbound_failures = sorted({(item.bundle, item.address, attempt_key(item.observation)): item
                                        for item in registry.unbound_failures}.values(),
                                       key=lambda item: (item.bundle, item.address or "", observation_order(item.observation)))
    return registry


def walk(item, context=()):
    if isinstance(item, dict):
        yield context, item
        for key, value in item.items():
            if isinstance(value, (dict, list)):
                yield from walk(value, (*context, key))
    elif isinstance(item, list):
        for index, value in enumerate(item):
            yield from walk(value, (*context, str(index)))


def archive_path(row):
    return next((row[key] for key in ("path", "raw_path", "archive_path", "archive", "file")
                 if isinstance(row.get(key), str)), None)


def failure_evidence(directory, filename, context, archive):
    if archive:
        for parent in (directory, (directory / filename).parent, directory / "raw"):
            candidate = parent / archive
            if candidate.is_relative_to(directory) and candidate.is_file():
                return f"{directory.name}/{candidate.relative_to(directory).as_posix()}"
    if filename.endswith(".report.md"):
        return f"report:{filename}:{context[0]}"
    return f"{directory.name}/{filename}#{'/'.join(context)}"


def recorded_at(row):
    return next((row[key] for key in ("observed_at", "collected_at", "fetched_at", "archived_at", "acquired_at", "captured_on", "date")
                 if business_date(row.get(key))), None)


def failure_reason(row, context=()):
    result = " ".join(str(row[key]) for key in ("failure_kind", "outcome", "reason", "finding", "error", "result", "basis", "result_or_error", "status")
                      if isinstance(row.get(key), str))
    result = re.sub(r"(?:无需|不需要|未)登录|without login|no login required", "", result, flags=re.I)
    status = str(row.get("http_status") or row.get("status") or "")
    for pattern, label in ((r"验证码|captcha", "captcha"), (r"登录|login", "login_wall"),
                           (r"empty.body|空正文|无正文|页面空|占位图|missing.content|zero.bytes", "empty_body"),
                           (r"429|rate.limit|限流", "http_429"), (r"timeout|timed.out|超时", "timeout"),
                           (r"TLS|SSL|certificate|证书", "tls_error"), (r"无时段|未取得营业时段|no.show|no.match", "missing_fact")):
        if re.search(pattern, result, re.I):
            return label
    http = re.search(r"(?<!\d)([45]\d{2})(?!\d)", status) or re.search(r"(?:HTTP[ _]+(?:Error\s+)?)([45]\d{2})\b", result, re.I)
    if http:
        return "http_" + http[1]
    if row.get("ok") is False or row.get("error") or row.get("failure_kind") or re.search(r"\b(fail\w*|network_error|blocked)\b|失败|阻断", result, re.I):
        return "capture_failed"
    if any(key == "failed_requests" for key in context) and archive_path(row):
        return "capture_failed"
    return None


def archive_rows(directory):
    for path in sorted(directory.rglob("*.json")):
        if path.name not in {"manifest.json", "evidence.json"} and not path.name.endswith("-evidence.json"):
            continue
        document = read_json(path)
        for context, row in walk(document):
            yield path.relative_to(directory).as_posix(), context, row


def sources_for(row, context):
    values = {row["source_id"]} if isinstance(row.get("source_id"), str) else set()
    for field in ("source_ids", "sources"):
        if isinstance(row.get(field), list):
            values.update(value for value in row[field] if isinstance(value, str))
    if context and context[-1].startswith("src_"):
        values.add(context[-1])
    return values


RESULT_FIELDS = {
    "opening": ("business_date", "weekdays", "opens_time", "closes_time", "opens_at", "closes_at", "closed", "valid_from", "valid_to"),
    "admission": ("amount_minor", "currency", "unit", "audience", "effective_from", "effective_to"),
    "per_capita": ("amount_minor", "currency", "unit", "effective_from", "effective_to"),
    "supply": ("food_id", "vendor_id", "effective_from", "effective_to"),
    "session": ("business_date", "starts_at", "ends_at", "business_status"),
    "regular_session": ("schedule_text",), "coordinates": ("coordinate_system", "entrance_place_id"),
    "business_status": ("business_status", "closed", "valid_to"),
}


def recorded_value(row, fact):
    fields = ", ".join(f"{key}={row[key]}" for key in RESULT_FIELDS[fact]
                       if row.get(key) not in (None, "", "unknown"))
    return fields or "已有对应字段的参考证据，未作实时核实"


class Builder:
    def __init__(self, rows, registry):
        self.rows = rows
        self.registry = registry
        self.sources = dict(rows.get("source", {}))
        self.vendors = vendor_locations(rows)
        self.routes = {(*target_key(route), route.address): route for route in registry.routes}
        self.known_objects = {key for kind in ("place", "vendor", "food", "program") for key in rows.get(kind, {})}
        self.names = {(row["item_type"], row.get(row["item_type"] + "_id")): row["title"]
                      for row in rows.get("catalog_item", {}).values()}

    def name(self, kind, object_id):
        row = self.rows.get(kind, {}).get(object_id, {})
        return (self.names.get((kind, object_id)) or row.get("name")
                or self.rows.get("place", {}).get(row.get("place_id"), {}).get("name"))

    def add(self, targets, address, source, bundle, item, coordinate_scope=None):
        for target in sorted(targets):
            key = (*target, address)
            if key not in self.routes:
                route = default_route(target, address, source, bundle, self.name(*target[:2]))
                self.routes[key] = route
                self.registry.routes.append(route)
            route = self.routes[key]
            if route.first_bundle is None:
                route.first_bundle = bundle
            if item.source_id:
                route.source_ids.append(item.source_id)
            if target[2] == "coordinates" and coordinate_scope and coordinate_scope not in route.coordinate_scopes:
                route.coordinate_scopes = sorted([*route.coordinate_scopes, coordinate_scope])
            route.observations.append(item)

    def link(self, kind, row, ids, evidence, bundle=None, *, field=None, changed=None, captures=None):
        targets = fact_targets(kind, row, self.rows, field=field, changed=changed, place_vendors=self.vendors)
        for source_id in sorted(ids):
            source = self.sources.get(source_id, {})
            capture = (captures or {}).get(source_id, {})
            address = public_url(source.get("url")) or public_url(capture.get("url"))
            if not address:
                continue
            locator = source.get("locator") or ""
            poi = row.get("external_poi_id")
            if not targets and kind in {"place", "vendor"} and poi and poi in address:
                targets_for_source = fact_targets(kind, row, self.rows, changed={"external_poi_id"}, place_vendors=self.vendors)
            elif not targets and kind == "program" and re.search(r"常规|每[日天周]|周表", locator):
                targets_for_source = fact_targets(kind, row, self.rows, changed={"schedule_text"})
            else:
                targets_for_source = targets
            when = recorded_at(capture) or recorded_at(source) or recorded_at(row)
            coordinate_scope = "entrance" if kind == "place_entrance" or kind == "place" and field == "entrance_place_id" else "point"
            for target in targets_for_source:
                self.add({target}, address, source or capture, bundle,
                         observation("success", evidence, when=when, source_id=source_id, result=recorded_value(row, target[2])),
                         coordinate_scope)

    def database_links(self):
        package_sources, self.sources = self.sources, self.rows.get("source", {})
        for evidence in self.rows.get("fact_evidence", {}).values():
            if evidence.get("publish_status") != "published":
                continue
            kind = canonical(evidence["object_type"])
            row = self.rows.get(kind, {}).get(evidence["object_id"])
            source = self.sources.get(evidence["source_id"], {})
            if row and not row.get("is_demo") and not source.get("is_demo") and source.get("publish_status", "published") == "published":
                self.link(kind, row, {evidence["source_id"]}, f"fact_evidence:{evidence['evidence_id']}", field=evidence.get("field"))
        self.sources = package_sources

    def add_packages(self, directories):
        packages = [(directory, list(bundle_records(directory)), list(archive_rows(directory))) for directory in directories]
        for directory, records, archives in packages:
            for _, kind, (operation, _, object_id, payload) in records:
                if operation == "withdraw":
                    continue
                if kind == "source":
                    self.sources[object_id] = {**self.sources.get(object_id, {}), **payload}
                if kind in {"place", "vendor", "food", "program"} and object_id:
                    self.known_objects.add(object_id)
            self.register_links(directory, records, archives)
        return packages

    def register_links(self, directory, records, archives):
        current_rows = self.rows
        scoped = {kind: dict(rows) for kind, rows in current_rows.items()}
        for _, kind, (operation, _, object_id, payload) in records:
            if operation != "withdraw" and object_id:
                bucket = scoped.setdefault(kind, {})
                bucket[object_id] = {**bucket.get(object_id, {}), **payload}
                if kind in {"place", "vendor", "food", "program"}:
                    bucket[object_id].setdefault(kind + "_id", object_id)
        self.rows, self.vendors = scoped, vendor_locations(scoped)
        captures = {}
        for _, context, row in archives:
            if not failure_reason(row, context) and (public_url(row.get("url")) or recorded_at(row)):
                for source_id in sources_for(row, context):
                    captures.setdefault(source_id, row)
        for path, kind, (operation, _, object_id, payload) in records:
            evidence = f"{directory.name}/{path.relative_to(directory).as_posix()}#{object_id}"
            if operation == "withdraw" or kind == "source" or payload.get("is_demo"):
                continue
            if kind == "fact_evidence":
                target_kind = canonical(payload.get("object_type"))
                target = scoped.get(target_kind, {}).get(payload.get("object_id"), {})
                self.link(target_kind, target, {payload["source_id"]}, evidence, directory.name,
                          field=payload.get("field"), captures=captures)
            else:
                row = scoped.get(kind, {}).get(object_id, payload)
                self.link(kind, row, set(payload.get("source_ids", [])), evidence, directory.name,
                          changed=payload, captures=captures)
        for filename, context, row in archives:
            if row.get("field") in {*FIELD_FACTS, "price_band_text"} and row.get("place_id") and not failure_reason(row, context):
                target = scoped.get("place", {}).get(row["place_id"], {})
                self.link("place", target, sources_for(row, context), f"{directory.name}/{filename}#{'/'.join(context)}",
                          directory.name, field=row["field"], captures=captures)
        self.rows, self.vendors = current_rows, vendor_locations(current_rows)

    def register_failures(self, packages, reports):
        indexes = defaultdict(set)
        for route in self.registry.routes:
            for source_id in route.source_ids:
                indexes[source_id].add(target_key(route))
            indexes[route.address].add(target_key(route))
        for directory, _, archives in packages:
            observations = list(archives)
            report = reports.get(directory.name)
            if report:
                observations.extend(report_failures(report, archives))
            for filename, context, row in observations:
                if reason := failure_reason(row, context):
                    self.add_failure(directory, filename, context, row, reason, indexes)
            explicit = directory / "route_attempts.json"
            if explicit.is_file():
                self.explicit_observations(directory.name, read_json(explicit))

    def add_failure(self, directory, filename, context, row, reason, indexes):
        bundle = directory.name
        ids = sources_for(row, context)
        source_id = next(iter(sorted(ids)), None)
        source = self.sources.get(source_id, {})
        address = public_url(row.get("url")) or public_url(source.get("url"))
        archive = archive_path(row)
        evidence = failure_evidence(directory, filename, context, archive)
        item = observation("failure", evidence, when=recorded_at(row), source_id=source_id, reason=reason)
        targets = self.failure_targets(row, archive, address, ids, indexes)
        if bundle == "20261125-vendor-program-media" or row.get("media_id") or any("image" in key for key in context):
            targets = set()
        if address and targets:
            self.add(targets, address, source, bundle, item)
        else:
            self.registry.unbound_failures.append(UnboundFailure(address=address, bundle=bundle, observation=item))

    def failure_targets(self, row, archive, address, ids, indexes):
        targets = set().union(*(indexes[key] for key in (*ids, address)))
        if row.get("fact_type") in FACT_LABELS and row.get("object_type") in {"place", "vendor", "program", "food"} and row.get("object_id"):
            return {(row["object_type"], row["object_id"], row["fact_type"])}
        explicit = {row[key] for key in ("place_id", "vendor_id", "food_id", "program_id") if isinstance(row.get(key), str)}
        matched = {object_id for object_id in self.known_objects if archive and re.search(
            rf"(?<![a-z0-9]){re.escape(object_id)}(?![a-z0-9])", archive)} if not explicit and archive else set()
        if explicit or matched:
            targets = {target for target in targets if target[1] in explicit | matched}
        return targets

    def explicit_observations(self, bundle, records):
        by_id = {route.route_id: route for route in self.registry.routes}
        for row in records:
            route = by_id.get(row["route_id"])
            when = row.get("observed_at")
            if not route or row.get("outcome") not in OUTCOMES or not business_date(when) or not row.get("result"):
                raise ValueError(f"无效的路线复查记录：{bundle}")
            if row["outcome"] == "failure" and not row.get("reason"):
                raise ValueError(f"失败复查记录缺原因：{bundle}")
            route.observations.append(observation(row["outcome"], f"{bundle}/{row.get('path', 'route_attempts.json')}",
                                                  when=when, result=row["result"], reason=row.get("reason")))


def report_failures(report, archives):
    paths = {Path(path).name: row for _, _, row in archives if (path := archive_path(row))}
    inside = False
    for index, line in enumerate(report.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("## ") or line.startswith("### "):
            inside = bool(re.search("失败|受阻", line))
        if not inside or not line.startswith("|"):
            continue
        urls = re.findall(r"https?://[^<>`\s|]+", line)
        files = re.findall(r"`((?:raw/)?[^`\s]+\.(?:txt|json|gz))`", line)
        if not urls and not files and not re.search(r"429|401|403|登录|验证|空正文|零字节", line):
            continue
        for file in files or [None]:
            archive = paths.get(Path(file).name, {}) if file else {}
            reason = failure_reason({"result": line})
            if not reason:
                continue
            if archive and failure_reason(archive):
                continue
            yield report.name, (str(index),), {**archive, "url": urls[0] if urls else archive.get("url"),
                                                "path": file, "reason": reason, "outcome": "failed"}


REPORT_BUNDLES = {"D19": "20261125-hours-coords", "D20": "20261125-dinner-vendors",
                  "D21": "20261125-vendor-program-media", "D22": "20261126-evening-segments",
                  "D23": "20261126-ticket-prices", "D24": "20261126-tourist-facts", "D25": "20261127-remaining-gaps"}


def build_registry(rows, registry, directories, reports, *, include_database=True):
    builder = Builder(rows, registry)
    packages = builder.add_packages(directories)
    if include_database:
        builder.database_links()
    builder.register_failures(packages, reports)
    return finalize(registry)


def statistics(registry):
    return {"routes": len(registry.routes), "needs_review": sum(route.needs_review for route in registry.routes),
            "by_fact": dict(sorted(Counter(route.fact_type for route in registry.routes).items())),
            "by_channel": dict(sorted(Counter(route.channel for route in registry.routes).items())),
            "with_failures": sum(route.last_failure is not None for route in registry.routes),
            "inactive": sum(route.status == "inactive" for route in registry.routes),
            "unbound_failures": len(registry.unbound_failures)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "merge"))
    parser.add_argument("bundle", nargs="?", type=Path)
    parser.add_argument("--database", default="bianliang_demo")
    parser.add_argument("--patches", type=Path, default=PATCHES)
    parser.add_argument("--reports", type=Path, default=PATCHES.parents[3] / "kaifeng-tasks")
    parser.add_argument("--routes", type=Path, default=ROUTE_DIR / "routes.json")
    args = parser.parse_args()
    if (args.action == "merge" and not (args.bundle and args.bundle.is_dir())
            or args.action == "init" and args.bundle is not None):
        parser.error("merge 需要有效的资料包目录，init 不接受资料包参数")
    registry = Registry.model_validate(read_json(args.routes)) if args.action == "merge" else Registry()
    directories = ([args.bundle.resolve()] if args.bundle else
                   sorted(path for path in args.patches.iterdir() if path.is_dir()))
    reports = {bundle: path for task, bundle in REPORT_BUNDLES.items()
               if (path := args.reports / f"{task}.report.md").is_file()}
    with readonly(args.database) as session:
        rows = load_rows(session, ("source", "fact_evidence", "place", "place_entrance", "program", "vendor", "food",
                                   "price_rule", "opening_rule", "regular_opening_rule", "food_supply", "show_session",
                                   "ticket_coverage", "catalog_item"))
    result = build_registry(rows, registry, directories, reports, include_database=args.action == "init")
    write_json(args.routes, result.model_dump(mode="json"), compact_rows=True)
    print(json.dumps(statistics(result), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
