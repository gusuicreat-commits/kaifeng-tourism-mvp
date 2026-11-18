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
        vendor.price_band_text = "高德人均参考65.00元（非菜品单价，不能直接用作固定预算）"
        session.get(content.CatalogItem, "vendor:f8_first").title = place.name
        another_place = catalog.place("f9_second", kind="restaurant", catalog=False)
        another_place.name = "灌汤包馆 · F9 用例"
        another_vendor = catalog.vendor("f9_second", another_place.place_id)
        another_vendor.price_band_text = "unknown"
        for identity, name, vendors in (
            ("f8_served", "F8 测试灌汤包", [vendor.vendor_id, another_vendor.vendor_id]),
            ("f8_without_shop", "F8 未补门店", []),
        ):
            food = catalog.food(identity, vendors)
            food.name = name
            item = session.get(content.CatalogItem, f"food:{identity}")
            item.title, item.sort_order = name, -1
            if vendors:
                item.media = [{"kind": "image", "path": "/images/foods/xiaolongbao.jpg"}]
        supply = session.get(content.FoodSupply, "supply:f8_served:f8_first")
        supply.planning_note = "依据店名，未见菜单"
        team_supply = session.get(content.FoodSupply, "supply:f8_served:f9_second")
        team_supply.planning_note = "已有团队或公开来源资料，按 MVP 参考准入；不等于人工核实、实时营业、当日供应或现场通行保证。"
        team_supply.evidence_note = "队员回填该分店供应灌汤包；作为分店供应参考，现场售罄情况未知。"
        menu_supply = catalog.add(content.FoodSupply, supply_id="f9-menu-supply", food_id="f8_served",
                                  vendor_id=another_vendor.vendor_id, evidence_note="热门餐点图文条目：灌汤包。")
        menu_supply.planning_note = "分店平台菜式有图文条目，实际供应以店内为准。"
        source = catalog.add(content.Source, source_id="f9-menu", name="F9 分店菜单",
                             source_type="platform_listing", url="https://example.invalid/f9/menu")
        session.add(content.FactEvidence(object_type="food_supply", object_id=menu_supply.supply_id,
                                         source_id=source.source_id))
        session.add(content.RegularOpeningRule(regular_rule_id="f8-hours", place_id=place.place_id,
                                                opens_time=time(10), closes_time=time(20), valid_from=date(2026, 1, 1), **COMMON))
