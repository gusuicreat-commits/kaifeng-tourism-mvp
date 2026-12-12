"""Synthetic F3 facts and adapters, installed only in the disposable v2 test server."""
from datetime import date, timedelta
import os

from sqlalchemy.engine import make_url

from bianliang.assistant.client import ScriptedModelClient
from bianliang.content import models as content
from bianliang.db import SessionLocal
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.planning.handler import make_handler
from bianliang.planning.transfers import Estimate
from bianliang.providers.api import DatabaseSession
from bianliang.providers.schemas import Outcome, Source, failure
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore
from bianliang.workspace.models import InterestSnapshot

FIRST = date(2026, 10, 27)
S15_FIRST = date(2031, 11, 19)
S17_DAY = date(2026, 11, 21)
S18_FIRST = date(2031, 11, 21)


def seed():
    database = make_url(os.environ["BL_DATABASE_URL"]).database
    if not database.startswith("bianliang_v2_e2e_"):
        raise RuntimeError("F3 fixtures require the disposable v2 test database")
    from tests.planning_helpers import PlanningCatalog

    with SessionLocal.begin() as session:
        catalog = PlanningCatalog(session)
        for identity, name, day in (("f3_garden", "清明上河园 · F3 合成用例", FIRST),
                                    ("f3_fu", "开封府 · F3 合成用例", FIRST + timedelta(days=1)),
                                    ("f3_hotel", "汴梁测试客栈", None)):
            row = catalog.place(identity, kind="hotel" if day is None else "scenic")
            row.name = name
            row.longitude, row.latitude, row.coordinate_system = 114.35, 34.8, "gcj02"
            session.get(content.CatalogItem, f"place:{identity}").title = name
            if day:
                catalog.opening(identity, day=day)
                catalog.opening(identity, day=S15_FIRST + (day - FIRST))
                catalog.opening(identity, day=S18_FIRST + (day - FIRST))
        market = catalog.place("s18_market", "night_market")
        market.name = "书店街夜市 · S18 合成用例"
        market.longitude, market.latitude, market.coordinate_system = 114.351, 34.8, "gcj02"
        session.get(content.CatalogItem, "place:s18_market").title = market.name
        catalog.opening(market.place_id, "16:00", "21:00", day=S18_FIRST)
        session.get(content.Place, "f3_fu").suggested_stay_range = {"min_minutes": 120, "max_minutes": 180}
        for identity, name, day in (("f3_diyilou", "第一楼", FIRST),
                                    ("f3_huangjia", "黄家老店", FIRST + timedelta(days=1))):
            catalog.place(identity, kind="restaurant", catalog=False).name = name
            catalog.vendor(identity, identity)
            session.get(content.CatalogItem, f"vendor:{identity}").title = name
            catalog.opening(identity, day=day)
        catalog.add(content.PriceRule, price_rule_id="f3-garden-price", object_type="place",
                    object_id="f3_garden", amount_minor=10000, unit="person")
        park = catalog.place("s17_garden")
        park.name = "清明上河园 · S17 合成用例"
        park.suggested_stay_min = 360
        session.get(content.CatalogItem, "place:s17_garden").title = park.name
        catalog.opening(park.place_id, day=S17_DAY)
        for identity, name, start in (("s17_show1", "测试短剧甲", "10:00"), ("s17_show2", "测试短剧乙", "11:00")):
            show = catalog.program(identity, park.place_id, start, None, day=S17_DAY)
            show.name = name
            session.get(content.CatalogItem, f"program:{identity}").title = name


class Transfers:
    def estimate(self, origin, destination, modes, day):
        mode = modes[0]
        unit = "vehicle" if mode in ("taxi", "drive") else "person"
        return Estimate(10, mode, {"kind": "fixture", "note": "合成交通估时，仅供 F3 测试。",
                                  "modes": {mode: {"distance_m": 2100, "cost": {
                                      "known": True, "amount_minor": 1500, "unit": unit}}}})


class Weather:
    def __init__(self):
        self.store = SnapshotStore(SessionLocal)

    def qweather_daily(self, lon, lat, day):
        def fetch():
            if day == FIRST:
                return Outcome("ok", {"temp_min": "8", "temp_max": "19", "text_day": "多云", "text_night": "晴"})
            return failure("out_of_range", "date_out_of_range")
        return self.store.query("qweather", "weather_daily", {"date": str(day), "lon": lon, "lat": lat},
                                Source(name="F3 synthetic weather", endpoint_path="fixture"), timedelta(0), fetch)

    def coordinate_gap(self, place_id, day):
        return self.store.query("qweather", "weather_daily", {"date": str(day)},
                                Source(name="F3 synthetic weather", endpoint_path="fixture"), timedelta(0),
                                lambda: failure("empty", "coordinate_unavailable"))


class Hotels:
    def __init__(self, store):
        self.store = store

    def flyai_hotel_search(self, check_in, check_out, adults, max_price=None):
        params = {"check_in": str(check_in), "check_out": str(check_out), "adults": adults,
                  "max_price": str(max_price) if max_price is not None else None}
        if check_in == S15_FIRST:
            return self.store.query("flyai", "hotel_search", params, Source(name="S15 synthetic hotels", endpoint_path="fixture"),
                timedelta(0), lambda: Outcome("ok", {"price_basis": "display_reference", "hotels": [
                    {"hotel_id": identity, "name": name, "address": "合成酒店地址", "price_minor": amount,
                     "price_display": f"¥{amount / 100:.2f}", "location": {"lon": lon, "lat": 34.8, "coordinate_system": "gcj02"}}
                    for identity, name, amount, lon in (("s15-near", "近景客栈", 15000, 114.351),
                                                       ("s15-backup", "备选客栈", 18000, 114.363),
                                                       ("s15-far", "城西客栈", 22000, 114.31))]}))
        return self.store.query("flyai", "hotel_search", params,
                                Source(name="F3 synthetic hotels", endpoint_path="fixture"), timedelta(0),
                                lambda: Outcome("ok", {"price_basis": "display_only", "hotels": [{
                                    "hotel_id": "f3-hotel", "name": "汴梁测试客栈", "address": "F3 合成地址",
                                    "price_display": "¥200起", "price_minor": 20000,
                                    "location": {"lon": 114.35, "lat": 34.8, "coordinate_system": "gcj02"}}]}))


def providers(session: DatabaseSession):
    with ProviderService(SnapshotStore(session=session)) as service:
        service.flyai = Hotels(SnapshotStore(session=session))
        yield service


def handlers():
    default = make_handler()

    def synthetic(ctx):
        # 每次排程各给一份估计：脚本只能用一次，整个测试服务共用一份时，先跑的用例会把它用掉，后面的只能用默认值。
        model = ScriptedModelClient([{"f3_garden": {"minutes": 175, "explanation": "按园内活动规模估计。"}}])
        return make_handler(provider=Transfers(), weather=Weather(), model_client=model)(ctx)
    s15 = make_handler(provider=Transfers(), weather=Weather(), hotels=Hotels(SnapshotStore(SessionLocal)))

    def s17(ctx):
        model = ScriptedModelClient([{
            "s17_show1": {"minutes": 25, "explanation": "按测试短剧甲的演出类型估算。"},
            "s17_show2": {"minutes": 20, "explanation": "按测试短剧乙的演出类型估算。"},
        }])
        return make_handler(provider=Transfers(), model_client=model)(ctx)

    def plan(ctx):
        with ctx.sessions() as session:
            entries = session.get(InterestSnapshot, ctx.input_snapshot.interest_snapshot_id).entries
        if any(row["item_id"] == "place:s17_garden" for row in entries):
            return s17(ctx)
        if ctx.input_snapshot.requirement_document["dates"]["value"] == {
            "start_date": str(S15_FIRST), "end_date": str(S15_FIRST + timedelta(days=1))
        } and any(row["item_id"].startswith("place:f3_") for row in entries):
            return s15(ctx)
        chosen = synthetic if any(row["item_id"].startswith("place:f3_") for row in entries) else default
        return chosen(ctx)

    registry = HandlerRegistry()
    registry.register("plan", plan)
    return registry
