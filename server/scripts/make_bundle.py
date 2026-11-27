"""Generate an import-ready review bundle from local JSON or YAML evidence."""

import argparse
import hashlib
import json
import re
import runpy
import shutil
from collections import defaultdict
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import UUID

import yaml
from pydantic import ConfigDict, create_model
from sqlalchemy import DateTime, select

from bianliang.content.maintenance.records import MANAGED, MODELS, get_record, identity, record_diff, record_schema, snapshot
from bianliang.content.maintenance.validation import Validation
from bianliang.content.models import ContentRevision
from scripts.catalog_files import FACT_LABELS, PATCHES, ROUTE_DIR, bundle_records, public_url, read_json, readonly, write_json
from scripts.source_routes import Registry

PREFIXES = {"source": "src", "price_rule": "price", "food_supply": "supply", "regular_opening_rule": "regular",
            "opening_rule": "open", "show_session": "session", "regular_show_session": "regshow",
            "place_entrance": "entrance"}
DEFAULT_FACT = {"planning_status": "candidate", "validation_status": "unverified",
                "rights_status": "internal_only", "business_status": "unknown"}
VALIDITY = {"business_date", "effective_from", "effective_to", "valid_from", "valid_to"}
VERIFY = '''from pathlib import Path

from scripts.make_bundle import verify_cli


if __name__ == "__main__":
    raise SystemExit(verify_cli(Path(__file__).resolve().parent))
'''


def slug(value):
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


@lru_cache
def partial_schema(kind):
    fields = {name: (field.rebuild_annotation(), None) for name, field in record_schema(kind).model_fields.items()
              if name not in MANAGED}
    return create_model(kind + "Patch", __config__=ConfigDict(extra="forbid"), **fields)


def validate_record(kind, operation, revision, object_id, payload):
    if not object_id or operation not in {"create", "update", "withdraw"}:
        raise ValueError(f"无效的对象编号或操作：{kind}")
    if operation == "create":
        if revision is not None:
            raise ValueError("新增记录不能带 base_revision")
        checked = record_schema(kind).model_validate(payload).model_dump(mode="json")
        if identity(kind, checked) != object_id:
            raise ValueError(f"对象编号不一致：{kind}/{object_id}")
        errors = Validation.dates(None, kind, checked)
        if errors:
            raise ValueError(f"日期结构不通过：{kind}/{object_id} {errors}")
    else:
        if type(revision) is not int or revision < 1:
            raise ValueError(f"更新或撤回必须给出 base_revision：{kind}/{object_id}")
        if operation == "withdraw" and set(payload) - ({"superseded_by"} if kind == "place" else set()):
            raise ValueError(f"撤回记录包含不可写字段：{kind}/{object_id}")
        partial_schema(kind).model_validate(payload)


def validate_directory(directory):
    records = {}
    for _, kind, entry in bundle_records(directory):
        operation, revision, object_id, payload = entry
        key = kind, object_id
        if key in records:
            raise ValueError(f"重复记录：{kind}/{object_id}")
        validate_record(kind, operation, revision, object_id, payload)
        records[key] = operation, revision, payload
    if not records:
        raise ValueError("资料包没有可导入的记录")
    return records


def record_type(fact, target, fields):
    if fact == "opening":
        return "regular_opening_rule" if {"valid_from", "valid_to", "regular_rule_id", "weekdays"} & fields else "opening_rule"
    if fact in {"admission", "per_capita"}:
        return target if "price_band_text" in fields else "price_rule"
    return {"supply": "food_supply", "session": "show_session", "regular_session": "regular_show_session",
            "coordinates": "place", "business_status": target}[fact]


def merge_value(payload, key, value):
    if key in payload and payload[key] != value:
        raise ValueError(f"对象、有效期或来源与 value 中的 {key} 不一致")
    payload[key] = value


def bind_target(payload, kind, target, *, creating):
    object_type, object_id = target["type"], target["id"]
    if kind == "price_rule":
        if creating or "object_type" in payload:
            merge_value(payload, "object_type", object_type)
        if creating or "object_id" in payload:
            merge_value(payload, "object_id", object_id)
        return
    owner_field = {"opening_rule": "place_id", "regular_opening_rule": "place_id", "show_session": "program_id",
                   "regular_show_session": "program_id",
                   "food_supply": "food_id", "place_entrance": "place_id"}.get(kind, kind + "_id")
    if object_type + "_id" == owner_field and (creating or owner_field in payload or kind == object_type):
        merge_value(payload, owner_field, object_id)
    elif creating and owner_field not in payload:
        raise ValueError(f"{kind} 需要明确 {owner_field}")


class Bundle:
    def __init__(self, manifest, input_dir, routes):
        self.manifest, self.input_dir = manifest, input_dir
        self.routes = {route.route_id: route for route in routes.routes}
        self.records = defaultdict(list)
        self.archives = {}
        self.facts = []
        self.ids = defaultdict(int)
        self.generated_sources = {}
        self.task = slug(manifest["task"])
        if not self.task:
            raise ValueError("task 必须包含英文字母或数字")

    def next_id(self, kind, abbreviation):
        prefix = slug(self.manifest.get("prefixes", {}).get(kind, PREFIXES.get(kind, kind)))
        short = slug(abbreviation) or "fact"
        if not prefix:
            raise ValueError(f"无效前缀：{kind}")
        self.ids[prefix, short] += 1
        return f"{prefix}_{self.task}_{short}_{self.ids[prefix, short]:03d}"

    def archive(self, file, *, source_id=None, url=None, observed_at=None):
        path = (self.input_dir / file).resolve(strict=True)
        if not path.is_file() or path.name in {".env", "manifest.json"} or path.name.startswith(".env."):
            raise ValueError("原文路径必须是资料文件，不能使用环境配置或清单")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        name = f"raw/{digest[:12]}-{path.name}"
        entry = self.archives.setdefault(name, (path, {"path": name, "sha256": digest, "bytes": path.stat().st_size,
                                                      "source_ids": [], "urls": [], "observed_at": observed_at}))[1]
        if source_id and source_id not in entry["source_ids"]:
            entry["source_ids"].append(source_id)
        if url and url not in entry["urls"]:
            entry["urls"].append(url)
        return name

    def declared_sources(self):
        for alias, spec in self.manifest.get("sources", {}).items():
            payload = dict(spec["value"])
            payload.setdefault("source_id", alias)
            if payload["source_id"] != alias:
                raise ValueError("sources 的键必须与 source_id 一致")
            if payload.get("url") and not public_url(payload["url"]):
                raise ValueError(f"来源 {alias} 的 URL 不是公开地址")
            if spec.get("raw_file"):
                self.archive(spec["raw_file"], source_id=alias, url=payload.get("url"),
                             observed_at=payload.get("observed_at") or payload.get("collected_at"))
            self.records["source"].append(payload)

    def resolve_source(self, reference, row, abbreviation):
        ref = {"reference": reference} if isinstance(reference, str) else reference
        value = ref["reference"]
        raw = ref.get("raw_file") or row.get("raw_file")
        route = self.routes.get(value)
        if value.startswith("route_") and route is None:
            raise ValueError(f"未知路线：{value}")
        address = public_url(ref.get("url") or (route.address if route else value))
        source_id = ref.get("source_id")
        if route and (route.fact_type, route.object.type, route.object.id) != (
                row["fact"], row["object"]["type"], row["object"]["id"]):
            raise ValueError(f"路线与对象或事实类型不一致：{route.route_id}")
        if route and "{" in route.address and not ref.get("url"):
            raise ValueError("地址模板需给出本轮实际读取的 url")
        if not address and (route or value.startswith(("http:", "https:"))):
            raise ValueError("来源必须是公开网址")
        if address and source_id is None:
            source_id = self.new_source(ref, row, abbreviation, address, raw, route)
        if not address and not source_id:
            if not re.fullmatch(r"[a-zA-Z0-9_:-]+", value):
                raise ValueError("来源引用必须是已有来源编号、路线编号或公开网址")
            source_id = value
        path = self.archive(raw, source_id=source_id, url=address, observed_at=row.get("observed_at")) if raw else None
        return source_id, path

    def new_source(self, ref, row, abbreviation, address, raw, route):
        observed = ref.get("observed_at") or row.get("observed_at") or row.get("value", {}).get("observed_at")
        if not raw or not observed:
            raise ValueError("为路线或网址新建来源时必须提供原文及观测时刻")
        key = address, observed, str((self.input_dir / raw).resolve())
        if key not in self.generated_sources:
            source_id = self.next_id("source", abbreviation)
            channel = {"official": "official", "government": "government", "ticket_platform": "travel_platform",
                       "map_review": "map", "guide": "public_web"}.get(route.channel if route else None, "public_web")
            self.records["source"].append({"source_id": source_id, "name": ref.get("name") or urlsplit(address).hostname,
                                           "source_type": ref.get("source_type") or channel, "url": address,
                                           "collected_at": observed, "observed_at": observed,
                                           **DEFAULT_FACT, "planning_status": "reference"})
            self.generated_sources[key] = source_id
        return self.generated_sources[key]

    def record(self, row):
        target, fact = row["object"], row["fact"]
        if fact not in FACT_LABELS:
            raise ValueError("未知事实类型")
        payload = dict(row["value"])
        validity = row.get("validity", {})
        if set(validity) - VALIDITY:
            raise ValueError("validity 中有未知字段")
        for key, value in validity.items():
            merge_value(payload, key, value)
        kind = row.get("record_type") or record_type(fact, target["type"], set(payload))
        if kind not in MODELS or kind == "source":
            raise ValueError(f"该记录类型不能生成：{kind}")
        operation = row.get("operation", "create")
        if operation != "withdraw":
            bind_target(payload, kind, target, creating=operation == "create")
        abbreviation = row.get("abbreviation") or target["id"]
        refs = row.get("sources", row.get("source", []))
        if isinstance(refs, (str, dict)):
            refs = [refs]
        parsed = [self.resolve_source(ref, row, abbreviation) for ref in refs]
        if parsed:
            merge_value(payload, "source_ids", list(dict.fromkeys(source_id for source_id, _ in parsed)))
            if kind == "regular_show_session" and operation == "create":
                payload.setdefault("source_id", parsed[0][0])
                if payload["source_id"] not in payload["source_ids"]:
                    raise ValueError("常规场次主来源必须列在 sources 中")
        archives = {path for _, path in parsed if path}
        if row.get("raw_file") and not archives:
            archives.add(self.archive(row["raw_file"]))
        if not archives:
            raise ValueError(f"记录缺少原文文件：{target['id']}/{fact}")
        object_id = row.get("record_id") or identity(kind, payload)
        primary = list(MODELS[kind].__table__.primary_key.columns)
        if operation == "create" and object_id is None and len(primary) == 1:
            object_id = self.next_id(kind, abbreviation)
        if operation != "withdraw" and object_id is not None and len(primary) == 1:
            merge_value(payload, primary[0].key, object_id)
        if operation == "create" and "planning_status" in record_schema(kind).model_fields:
            for key, value in DEFAULT_FACT.items():
                payload.setdefault(key, value)
        revision = row.get("base_revision")
        validate_record(kind, operation, revision, object_id, payload)
        record = payload if operation == "create" else {"operation": operation, "base_revision": revision,
                                                          "object_id": object_id, "payload": payload}
        self.records[kind].append(record)
        self.facts.append({"record_type": kind, "record_id": object_id, "object": target, "fact_type": fact,
                           "source_ids": payload.get("source_ids", []), "paths": sorted(archives), "note": row.get("note")})

    def write(self, directory):
        for kind, rows in sorted(self.records.items()):
            write_json(directory / (kind + ".json"), {"format": "review-bundle/v2", "records": rows})
        for name, (original, _) in sorted(self.archives.items()):
            destination = directory / name
            destination.parent.mkdir(exist_ok=True)
            shutil.copyfile(original, destination)
        write_json(directory / "raw/manifest.json", {"format": "local-evidence/1",
                   "entries": [entry for _, entry in sorted(self.archives.values(), key=lambda value: value[1]["path"])],
                   "facts": self.facts})
        (directory / "verify.py").write_text(VERIFY, encoding="utf-8")
        (directory / "README.md").write_text(self.readme(), encoding="utf-8")
        if self.manifest.get("route_attempts"):
            write_json(directory / "route_attempts.json", self.manifest["route_attempts"])

    def readme(self):
        title = self.manifest.get("title", self.manifest["task"])
        counts = "\n".join(f"- `{kind}.json`：{len(rows)} 条" for kind, rows in sorted(self.records.items()))
        return (f"# {title}\n\n## 范围与取舍\n\n{counts}\n\n"
                "逐项取舍和原文索引见 `raw/manifest.json`。资料包不代表已经人工核实或发布。\n\n"
                "## 验收\n\n先在演示库副本走生产导入、校验、发布，再从仓库根目录执行：\n\n"
                "```sh\nPYTHONPATH=server .venv/bin/python <资料包目录>/verify.py <数据库名> <发布变更集 UUID>\n```\n\n"
                "常规场次使用 `regular_show_session`，不要用逐日场次或旧节目单代替。\n")


def verify_archives(directory):
    for entry in read_json(directory / "raw/manifest.json")["entries"]:
        path = (directory / entry["path"]).resolve()
        if not path.is_relative_to(directory.resolve() / "raw") or not path.is_file():
            raise ValueError("资料包原文路径不存在或超出 raw 目录")
        with path.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        if digest != entry["sha256"] or path.stat().st_size != entry["bytes"]:
            raise ValueError(f"资料包原文校验不通过：{entry['path']}")


def generate(manifest, input_dir, output, routes):
    if output.exists():
        raise ValueError("输出目录已存在，不覆盖已有资料包")
    bundle = Bundle(manifest, input_dir, routes)
    bundle.declared_sources()
    for row in manifest["records"]:
        bundle.record(row)
    if not bundle.facts:
        raise ValueError("没有待生成的资料记录")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".bundle-") as temp:
        staging = Path(temp) / "bundle"
        bundle.write(staging)
        validate_directory(staging)
        verify_archives(staging)
        staging.rename(output)
    return {kind: len(rows) for kind, rows in sorted(bundle.records.items())}


def normalized_snapshot(kind, payload):
    normalized = dict(payload)
    for column in MODELS[kind].__table__.columns:
        if isinstance(column.type, DateTime) and isinstance(normalized.get(column.key), str):
            instant = datetime.fromisoformat(normalized[column.key])
            if instant.tzinfo:
                normalized[column.key] = instant.astimezone(UTC).isoformat()
    return normalized


def compare_publication(session, expected, change_set_id):
    check = runpy.run_path(str(PATCHES / "verify_published_bundle.py"))["check"]
    result = check(session, expected, change_set_id)
    format_only = []
    for error in result["errors"][:]:
        if error.get("issues") != ["current_fields_differ_without_later_revision"]:
            continue
        kind, object_id = error["object"]
        revisions = select(ContentRevision).where(ContentRevision.object_type == kind, ContentRevision.object_id == object_id)
        released = session.scalar(revisions.where(ContentRevision.change_set_id == change_set_id))
        row = get_record(session, kind, object_id)
        before = normalized_snapshot(kind, released.snapshot)
        after = normalized_snapshot(kind, snapshot(row))
        diff = record_diff(before, after)
        if before["publish_status"] != after["publish_status"]:
            diff["publish_status"] = True
        if not diff:
            result["current_exact"] += 1
        else:
            later = session.scalar(revisions.where(ContentRevision.revision == row.revision)) if row.revision > released.revision else None
            if later is None or normalized_snapshot(kind, later.snapshot) != after:
                continue
            result["later_revisions"].append({"object": error["object"], "fields": sorted(diff), "change_set_id": later.change_set_id})
            result["later_revision_count"] += 1
        format_only.append(error["object"])
        result["errors"].remove(error)
    result["timestamp_format_only"] = format_only
    return result


def verify_cli(directory):
    parser = argparse.ArgumentParser(description="核对资料包原文、发布变更集及当前记录（只读）")
    parser.add_argument("database")
    parser.add_argument("change_set_id", type=UUID)
    args = parser.parse_args()
    verify_archives(directory)
    expected = validate_directory(directory)
    with readonly(args.database) as session:
        result = compare_publication(session, expected, args.change_set_id)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return int(bool(result["errors"]))


def yaml_dates(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list):
        return [yaml_dates(item) for item in value]
    if isinstance(value, dict):
        return {key: yaml_dates(item) for key, item in value.items()}
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--routes", default=ROUTE_DIR / "routes.json", type=Path)
    args = parser.parse_args()
    if args.manifest.resolve().name == ".env" or args.manifest.resolve().name.startswith(".env."):
        parser.error("不能使用环境配置文件")
    manifest = (yaml_dates(yaml.safe_load(args.manifest.read_text(encoding="utf-8-sig")))
                if args.manifest.suffix.lower() in {".yaml", ".yml"} else read_json(args.manifest))
    routes = Registry.model_validate(read_json(args.routes)) if args.routes.is_file() else Registry()
    print(json.dumps(generate(manifest, args.manifest.resolve().parent, args.output, routes), ensure_ascii=False))


if __name__ == "__main__":
    main()
