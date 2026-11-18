from datetime import date, time
import os

from sqlalchemy.engine import make_url

from bianliang.content import models as content
from bianliang.db import SessionLocal
from tests.planning_helpers import COMMON, PlanningCatalog


def seed():
    if not make_url(os.environ["BL_DATABASE_URL"]).database.startswith("bianliang_v2_e2e_"):
        raise RuntimeError("F8 fixtures require the disposable v2 test database")
    with SessionLocal.begin() as session:
        catalog = PlanningCatalog(session)
        place = catalog.place("f8_first", kind="restaurant", catalog=False)
        place.name, place.address = "第一楼 · F8 用例", "F8 测试地址"
        vendor = catalog.vendor("f8_first", place.place_id)
        vendor.price_band_text = "人均 30 元"
        session.get(content.CatalogItem, "vendor:f8_first").title = place.name
        for identity, name, vendors in (
            ("f8_served", "F8 测试灌汤包", [vendor.vendor_id]), ("f8_without_shop", "F8 未补门店", []),
        ):
            food = catalog.food(identity, vendors)
            food.name = name
            item = session.get(content.CatalogItem, f"food:{identity}")
            item.title, item.sort_order = name, -1
            if vendors:
                item.media = [{"kind": "image", "path": "/images/foods/xiaolongbao.jpg"}]
        supply = session.get(content.FoodSupply, "supply:f8_served:f8_first")
        supply.planning_note = "依据店名，未见菜单"
        session.add(content.RegularOpeningRule(regular_rule_id="f8-hours", place_id=place.place_id,
                                                opens_time=time(10), closes_time=time(20), valid_from=date(2026, 1, 1), **COMMON))
