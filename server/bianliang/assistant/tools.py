import asyncio
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model, model_validator
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from bianliang.content import repo
from bianliang.content.models import CatalogItem, Place, Program, Vendor
from bianliang.jobs.models import PlanningJob
from bianliang.jobs.service import job_view
from bianliang.planning.api import columns, get_candidate
from bianliang.planning.models import CandidatePlan, ConflictReport
from bianliang.providers.coordinates import place_point
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore
from bianliang.time_words import SHOW_WINDOW_HINT
from bianliang.workflow.state import local_today, read_state



def resolve_place(session, identity):
    """路程、天气工具的地点参数：接受地点 ID，也接受 catalog_search 返回的目录 ID（节目、店铺按其所在地点）。"""
    place = session.get(Place, identity)
    if place is not None:
        return place
    item = session.scalar(select(CatalogItem).where(CatalogItem.item_id == identity,
                                                    CatalogItem.publish_status == "published"))
    if item is None:
        return None
    owner = (session.get(Program, item.program_id) if item.program_id
             else session.get(Vendor, item.vendor_id) if item.vendor_id else None)
    place_id = item.place_id or (owner.place_id if owner is not None else None)
    return session.get(Place, place_id) if place_id else None

class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


def arguments(name, **fields):
    return create_model(name, __base__=Args, **fields)


class Sessions(Args):
    item_id: str
    date: date
    window_start: str | None = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    window_end: str | None = Field(default=None, pattern=r"^(?:(?:[01][0-9]|2[0-3]):[0-5][0-9]|24:00)$")

    @model_validator(mode="after")
    def valid_window(self):
        if (self.window_start or "00:00") >= (self.window_end or "24:00"):
            raise ValueError("invalid_window")
        return self


SCHEMAS = {
    "catalog_search": arguments("CatalogSearch", q=(str, Field(min_length=1, max_length=200)),
                                type=(Literal["place", "program", "food", "vendor"] | None, None),
                                limit=(int, Field(default=10, ge=1, le=10, strict=True))),
    "catalog_detail": arguments("CatalogDetail", item_id=(str, ...), date=(date | None, None)),
    "sessions_on_date": Sessions,
    "food_suppliers": arguments("Suppliers", food_item_id=(str, ...)),
    "weather": arguments("Weather", place_id=(str, ...), date=(date, ...)),
    "route_estimate": arguments("Route", from_place_id=(str, ...), to_place_id=(str, ...),
                                mode=(Literal["walk", "drive", "taxi", "transit"], ...), date=(date, ...), time=(time | None, None)),
    "hotel_search": arguments("Hotels", check_in=(date, ...), check_out=(date, ...),
                              adults=(int, Field(ge=1, le=20, strict=True)), max_price=(Decimal | None, Field(default=None, gt=0))),
    "trip_state": arguments("TripState"), "candidate_detail": arguments("Candidate", candidate_id=(UUID, ...)),
    "conflict_report": arguments("Conflict", report_id=(UUID, ...)), "job_status": arguments("Job", job_id=(UUID, ...)),
}


def tool_schemas(names):
    descriptions = {
        "catalog_search": "按名称或别名在开封目录里查地点(place)、节目(program)、美食(food)、店铺(vendor)。只按字面匹配，不是语义搜索："
                          "q 写一个具体名称，如“清明上河园”“灌汤包”，不要写“晚上 演出”这类描述或几个词连在一起；"
                          "查空说明目录里没有这个名称，换近义说法通常也查不到。想知道某地某时段有哪些节目用 sessions_on_date。"
                          "返回的 item_id 可直接用于其他工具。",
        "route_estimate": "估算两地之间的交通时间。from_place_id、to_place_id 直接用 catalog_search 返回的 item_id"
                          "（地点、节目、店铺都可以，按其所在地点算）。time 是出发时间 HH:MM，必填；"
                          "游客没说时自己选一个合理的出发时间，并在回答里说明是按几点估的。",
        "weather": "查询某地某日的天气预报。place_id 直接用 catalog_search 返回的 item_id。",
        "catalog_detail": "查询指定对象及日期的资料。开门、关门、最晚入园必须依据 date 对应的 opening 开放规则回答，不能由节目场次推断；没有开放规则就说该日开放时间待补。",
        "sessions_on_date": f"按指定日期查询节目或地点的场次，不用于推断开放时间。item_id 接受 program 或 place 目录 ID；window_start/window_end 按开始时间筛选，含 start、不含 end，end 可为 24:00。{SHOW_WINDOW_HINT}，询问某时段的节目时应传对应窗口。place 包含园内节目，返回 item_id、title、starts、ends_known 的紧凑分组及完整 period_counts、total_sessions；超过 25 个节目时截断并提示缩小窗口。无当日场次时返回最近有场次日期，不换日复用；已发布场次不代表核实照常演出。",
    }
    return [{"type": "function", "function": {"name": name, "description": descriptions.get(name, name),
             "parameters": SCHEMAS[name].model_json_schema()}} for name in names]


def result(status="ok", data=None, *, sources=None, scope=None, gaps=None, error=None, as_of=None):
    return jsonable_encoder({"status": status, "data": data, "sources": sources or [],
                             "as_of": as_of or datetime.now(UTC), "scope": scope or {}, "gaps": gaps or [], "error": error})


def provider_result(value):
    raw = value.model_dump(mode="json")
    expired = value.valid_until is not None and value.valid_until <= datetime.now(UTC)
    status = "unavailable" if expired or value.status not in ("ok", "empty") else value.status
    return result(status, value.data if not expired else None, sources=[raw["source"], {"snapshot_id": raw["snapshot_id"]}],
                  as_of=value.fetched_at, scope={"params": raw["params"], "valid_until": raw["valid_until"]},
                  gaps=[{"reason": "expired" if expired else value.status}] if status != "ok" else [],
                  error={"code": "expired"} if expired else raw["error"])


class ReadTools:
    def __init__(self, session, owner, trip_id, allowed, *, provider_query=None):
        self.session, self.owner, self.trip_id, self.allowed = session, owner, trip_id, allowed
        self.provider_query = provider_query
        self.provider_sessions = sessionmaker(bind=session.get_bind().engine, expire_on_commit=False)

    async def __call__(self, name, raw):
        if name not in self.allowed:
            return result("invalid_args", error={"code": "tool_not_allowed"})
        try:
            # The current trip is always injected; the model cannot select another workspace.
            args = SCHEMAS[name].model_validate({key: value for key, value in raw.items() if key != "trip_id"})
        except (ValidationError, AttributeError, TypeError):
            return result("invalid_args", error={"code": "invalid_args"})
        values = args.model_dump()
        if name in ("weather", "route_estimate", "hotel_search"):
            if name == "hotel_search" and args.check_out <= args.check_in:
                return result("invalid_args", error={"code": "invalid_dates"})
            if name == "route_estimate" and args.time is None:
                return result("partial", gaps=[{"field": "time", "reason": "departure_time_required"}])
            if self.provider_query is not None:
                return provider_result(await self.provider_query(name, values))
            points = {key: place_point(resolve_place(self.session, identity)) for key, identity in values.items()
                      if key in ("place_id", "from_place_id", "to_place_id")}
            return provider_result(await asyncio.to_thread(self.external_query, name, values, points, self.provider_sessions, self.trip_id))
        return self.local_query(name, args)

    @staticmethod
    def external_query(name, args, points, sessions, trip_id):
        with ProviderService(SnapshotStore(sessions=sessions, trip_id=trip_id, persist=trip_id is not None)) as service:
            if name == "weather":
                point = points["place_id"]
                return service.qweather.qweather_daily(*point, args["date"]) if point else service.qweather.coordinate_gap(args["place_id"], args["date"])
            if name == "route_estimate":
                return service.amap.route(points["from_place_id"], points["to_place_id"], args["mode"], args["date"], args["time"])
            return service.flyai.flyai_hotel_search(args["check_in"], args["check_out"], args["adults"], args["max_price"])

    def local_query(self, name, args):
        session = self.session
        if name == "catalog_search":
            data = repo.list_catalog(session, args.type, args.q, args.limit, 0)
            return result("ok" if data["items"] else "empty", data)
        if name in ("catalog_detail", "sessions_on_date", "food_suppliers"):
            identity = args.food_item_id if name == "food_suppliers" else args.item_id
            item = session.scalar(select(CatalogItem).where(CatalogItem.item_id == identity,
                                                           CatalogItem.publish_status == "published"))
            if item is None:
                return result("empty", gaps=[{"reason": "item_not_found"}])
            day = getattr(args, "date", None) or local_today()
            if name == "sessions_on_date":
                if item.item_type not in ("program", "place"):
                    return result("invalid_args", error={"code": "program_or_place_required"})
                query = repo.sessions_for_date if item.item_type == "program" else repo.sessions_at_place
                data = query(session, item.program_id if item.item_type == "program" else item.place_id,
                             day, args.window_start, args.window_end)
                data["item_id"] = item.item_id
                scope = {"date": str(day), "window_start": args.window_start, "window_end": args.window_end}
                gaps = [] if data["items"] else [{"reason": data["availability"]}]
                return result("ok" if data["items"] else "empty", data, scope=scope, gaps=gaps)
            if name == "food_suppliers":
                if item.item_type != "food":
                    return result("invalid_args", error={"code": "food_required"})
                data = repo.food_supplies(session, item.food_id)
                return result("ok" if data else "empty", data)
            data = repo.get_catalog_item(session, identity, day)
            gaps = []
            if item.item_type == "program" and not data["sessions"]["items"]:
                gaps.append({"reason": data["sessions"]["availability"], "date": str(day)})
            if item.item_type == "place" and not data["opening"]["items"]:
                gaps.append({"reason": "no_rule_for_date", "date": str(day)})
            return result("partial" if gaps else "ok", data, sources=data.get("sources", []), scope={"date": str(day)}, gaps=gaps)
        if name == "trip_state":
            return result(data=read_state(session, self.trip_id, self.owner))
        model, identity = {"candidate_detail": (CandidatePlan, getattr(args, "candidate_id", None)),
                           "conflict_report": (ConflictReport, getattr(args, "report_id", None)),
                           "job_status": (PlanningJob, getattr(args, "job_id", None))}[name]
        row = session.scalar(select(model).where(model.__mapper__.primary_key[0] == identity, model.trip_id == self.trip_id)
                             .execution_options(populate_existing=True))
        if row is None:
            return result("empty", gaps=[{"reason": "object_not_in_trip"}])
        from bianliang.planning.api import get_conflict_report

        data = get_candidate(identity, self.owner, session) if name == "candidate_detail" else (
            job_view(session, row).model_dump(mode="json") if name == "job_status" else columns(row))
        if name == "conflict_report":
            data = get_conflict_report(identity, self.owner, session)
        return result(data=data)
