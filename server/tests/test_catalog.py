from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from bianliang.content import api, models as m
from bianliang.content.repo import food_vendor_counts
from bianliang.db import get_session
from bianliang.main import app
from tests.planning_helpers import COMMON


def get_json(client, path, **params):
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_catalog_list_contract_and_pagination(client, imported_data):
    page = get_json(client, "/api/v2/catalog")
    assert page["total"] == 7 and len(page["items"]) == 7
    items = {item["item_id"]: item for item in page["items"]}
    place = items["place:p1"]
    assert place["cover"]["path"] == "/missing-image.jpg"
    assert place["data_level"] == {"has_coordinates": True, "has_description": True, "has_media": True}
    assert place["place"]["has_coordinates"] is True
    assert items["place:orphan"]["data_level"] == {"has_coordinates": False, "has_description": False, "has_media": False}
    assert items["program:pr1"]["cover"] is None
    assert items["program:pr1"]["place"]["place_id"] == "stage"
    assert items["vendor:v1"]["place"]["place_id"] == "restaurant"
    assert items["food:f1"]["place"] is None
    assert items["program:pr2"]["place"] is None
    for item in items.values():
        assert set(item["status"]) == {"planning_status", "validation_status", "is_demo", "business_status", "publish_status"}
        assert item["status"]["validation_status"] == "unverified"
        assert item["sources"] == [{"source_id": "src", "name": "测试来源", "source_type": "other", "url": None}]
    page2 = get_json(client, "/api/v2/catalog", limit=2, offset=2)
    assert page2["total"] == 7 and page2["items"] == page["items"][2:4]
    assert get_json(client, "/api/v2/catalog", offset=100)["items"] == []
    assert get_json(client, "/api/v2/catalog", type="place")["total"] == 3


@pytest.mark.parametrize(("query", "expected"), [
    ("gArDeN", "place:p1"), ("STAGEMAGIC", "program:pr1"), ("sweetcake", "food:f1"),
    ("eathub", "vendor:v1"), ("百分%", "place:p1"), ("under_score", "place:p1"), ("测试夜游", "place:night"),
])
def test_query_matches_title_and_aliases_case_insensitively(client, imported_data, query, expected):
    page = get_json(client, "/api/v2/catalog", q=query)
    assert page["total"] == 1
    assert page["items"][0]["item_id"] == expected


def test_query_uses_literal_substrings_and_never_parent_aliases_for_programs(client, imported_data):
    assert get_json(client, "/api/v2/catalog", q="% 測試")["total"] == 0
    assert get_json(client, "/api/v2/catalog", q="gArDeN", type="program")["total"] == 0
    assert get_json(client, "/api/v2/catalog", q="Garden 百分")["total"] == 0


def test_empty_filter_values_mean_unfiltered(client, imported_data):
    page = get_json(client, "/api/v2/catalog", type="", q="", limit=1000)
    assert page["total"] == len(page["items"]) == 7


@pytest.mark.parametrize("status", ["draft", "withdrawn"])
def test_unpublished_catalog_items_are_hidden(client, db_session, imported_data, status):
    db_session.execute(update(m.CatalogItem).where(m.CatalogItem.item_id == "place:p1").values(publish_status=status))
    page = get_json(client, "/api/v2/catalog")
    assert page["total"] == 6 and all(i["item_id"] != "place:p1" for i in page["items"])
    assert client.get("/api/v2/catalog/place:p1").status_code == 404


def test_place_detail_children_provenance_and_opening(client, imported_data):
    detail = get_json(client, "/api/v2/catalog/place:p1", date="2026-11-17")
    assert detail["place_id"] == "p1" and detail["coordinate_system"] == "unknown"
    assert detail["latitude"] == detail["longitude"] == 0
    assert detail["price_band_text"] == "unknown"
    assert len(detail["entrances"]) == len(detail["highlights"]) == len(detail["facilities"]) == 1
    assert detail["entrances"][0]["entrance_place_id"] == "gate"
    assert detail["highlights"][0]["description"] == "看点原文"
    assert [row["program_id"] for row in detail["programs"]] == ["pr1"]
    assert detail["programs"][0]["status"]["business_status"] == "cancelled"
    assert detail["opening"]["availability"] == "listed"
    rule = detail["opening"]["items"][0]
    assert rule["reentry"] == rule["reservation"] == "unknown"
    assert rule["ticket_required"] is None
    assert rule["business_date"] == "2026-11-17"
    assert rule["opens_at"].endswith("+08:00")
    for fact in [detail, *detail["entrances"], *detail["highlights"], *detail["facilities"], *detail["programs"], rule]:
        assert fact["status"]["validation_status"] == "unverified"
        assert fact["sources"][0]["source_id"] == "src"


def test_opening_without_matching_date_retains_text_without_expansion(client, imported_data):
    opening = get_json(client, "/api/v2/catalog/place:p1", date="2026-11-19")["opening"]
    assert opening == {"date": "2026-11-19", "items": [], "availability": "no_rule_for_date",
                       "hours_text": "每日 09:00–18:00，节假日以公告为准", "hours_text_note": "营业时间原文，未展开成当天事实"}


def test_sessions_are_date_exact_sorted_and_serialized_in_shanghai(client, imported_data):
    first = get_json(client, "/api/v2/catalog/program:pr1", date="2026-11-17")
    assert first["status"]["business_status"] == "cancelled"
    assert first["schedule_text"] == "09:00;14:00"
    sessions = first["sessions"]
    assert sessions["availability"] == "listed" and sessions["nearest_known_dates"] == []
    assert [s["session_id"] for s in sessions["items"]] == ["s_early", "s_late"]
    assert sessions["items"][1]["starts_at"] == "2026-11-17T14:00:00+08:00"
    assert all(s["business_date"] == "2026-11-17" for s in sessions["items"])
    assert all(s["sources"][0]["source_id"] == "src" for s in sessions["items"])
    second = get_json(client, "/api/v2/catalog/program:pr1", date="2026-11-18")["sessions"]
    assert [s["session_id"] for s in second["items"]] == ["s_next"]
    missing = get_json(client, "/api/v2/catalog/program:pr1", date="2026-11-19")["sessions"]
    assert missing == {"date": "2026-11-19", "items": [], "availability": "no_sessions_for_date",
                       "nearest_known_dates": ["2026-11-18", "2026-11-17"]}
    assert get_json(client, "/api/v2/catalog/program:pr2", date="2026-11-17")["sessions"]["items"] == []


def test_dated_ticket_quote_is_visible_only_on_its_day_and_never_prices_a_show(client, db_session, imported_data):
    from bianliang.planning.costs import price
    from bianliang.planning.facts import Facts, load_facts

    day = date(2026, 11, 19)
    hours = {"effective_from": datetime.fromisoformat("2026-11-18T16:00:00+00:00"),
             "effective_to": datetime.fromisoformat("2026-11-19T15:59:59+00:00")}
    rule = m.PriceRule(**(COMMON | hours | {"planning_status": "display_only"}), price_rule_id="seat-quote",
                       object_type="program", object_id="pr2", audience="adult", unit="person",
                       amount_minor=24900, raw_text="渠道成人票249元")
    source = m.Source(**COMMON, source_id="seat-source", name="当日票款", source_type="public_web")
    db_session.add_all([rule, source])
    db_session.flush()
    db_session.add(m.FactEvidence(object_type="price_rule", object_id=rule.price_rule_id, source_id=source.source_id))
    db_session.flush()

    path = "/api/v2/catalog/program:pr2"
    detail = get_json(client, path, date=str(day))
    assert detail["dated_ticket_notes"] == ["渠道成人票249元"]
    assert detail["sessions"]["items"] == []
    assert not price(Facts(load_facts(db_session)), "program", "pr2", day, {"size": 1})["known"]
    assert get_json(client, path, date="2026-11-20")["dated_ticket_notes"] == []
    source.publish_status = "withdrawn"
    db_session.flush()
    assert get_json(client, path, date=str(day))["dated_ticket_notes"] == []


def test_nearest_known_dates_are_unique_by_distance_and_capped_at_three(client, db_session, imported_data):
    for day in (22, 30):
        db_session.add(m.ShowSession(session_id=f"s_{day}", program_id="pr1", business_date=date(2026, 11, day),
                                    starts_at=datetime(2026, 11, day, 9, tzinfo=ZoneInfo("Asia/Shanghai")),
                                    planning_status="reference", validation_status="unverified",
                                    rights_status="internal_only", business_status="active"))
    db_session.flush()
    missing = get_json(client, "/api/v2/catalog/program:pr1", date="2026-11-20")["sessions"]
    assert missing["nearest_known_dates"] == ["2026-11-18", "2026-11-22", "2026-11-17"]


def test_default_date_is_shanghai_today(client, imported_data, monkeypatch):
    class FixedClock:
        @classmethod
        def now(cls, timezone):
            assert timezone.key == "Asia/Shanghai"
            return datetime(2026, 11, 18, 0, 30, tzinfo=timezone)

    monkeypatch.setattr(api, "datetime", FixedClock)
    sessions = get_json(client, "/api/v2/catalog/program:pr1")["sessions"]
    assert sessions["date"] == "2026-11-18"
    assert [s["session_id"] for s in sessions["items"]] == ["s_next"]


def test_food_and_vendor_follow_only_supply_relationships(client, imported_data):
    food = get_json(client, "/api/v2/catalog/food:f1")
    assert food["description"] is None
    assert len(food["supplies"]) == 1
    supply = food["supplies"][0]
    assert (supply["vendor_id"], supply["vendor_name"]) == ("v1", "测试店")
    assert supply["place"]["place_id"] == "restaurant"
    assert supply["evidence_note"] == "参考供应关系，不保证当天供应"
    assert supply["status"]["planning_status"] == "reference"
    assert supply["sources"][0]["source_id"] == "src"
    vendor = get_json(client, "/api/v2/catalog/vendor:v1")
    assert vendor["spiciness"] is None and vendor["price_band_text"] == "unknown"
    assert vendor["place"]["name"] == "测试店"
    assert [row["food_id"] for row in vendor["foods"]] == ["f1"]
    assert vendor["foods"][0]["supply"]["evidence_note"] == supply["evidence_note"]


def test_vendor_detail_includes_coordinates_without_a_place_catalog_item(client, db_session, imported_data):
    db_session.execute(update(m.Place).where(m.Place.place_id == "restaurant").values(
        longitude=114.350617, latitude=34.799345, coordinate_system="gcj02", address="测试店地址",
    ))
    assert client.get("/api/v2/catalog/place:restaurant").status_code == 404

    expected = {"place_id": "restaurant", "name": "测试店", "has_coordinates": True,
                "longitude": 114.350617, "latitude": 34.799345, "coordinate_system": "gcj02", "address": "测试店地址"}
    vendor = get_json(client, "/api/v2/catalog/vendor:v1")
    assert {field: vendor["place"][field] for field in expected} == expected
    page = get_json(client, "/api/v2/catalog", type="vendor")
    assert page["items"][0]["place"] == vendor["place"]
    food = get_json(client, "/api/v2/catalog/food:f1")
    assert food["supplies"][0]["place"] == vendor["place"]
    assert food["supplies"][0]["address"] == expected["address"]
    # 撤回的地点不公开坐标和地址。
    db_session.execute(update(m.Place).where(m.Place.place_id == "restaurant").values(publish_status="withdrawn"))
    hidden = get_json(client, "/api/v2/catalog/vendor:v1")["place"]
    assert (hidden["longitude"], hidden["latitude"], hidden["address"], hidden["has_coordinates"]) == (None, None, None, False)
    supply = get_json(client, "/api/v2/catalog/food:f1")["supplies"][0]
    assert supply["address"] is None and supply["place"]["address"] is None


def test_vendor_count_filters_before_pagination_and_keeps_vendor_search(client, db_session, imported_data):
    db_session.add_all([
        m.Food(food_id="lonely", name="无门店", **COMMON),
        m.FoodSupply(supply_id="second-evidence", food_id="f1", vendor_id="v1", **COMMON),
        m.Vendor(vendor_id="unpublished", publish_status="withdrawn", **COMMON),
    ])
    db_session.flush()
    db_session.add_all([
        m.CatalogItem(item_id="food:lonely", item_type="food", title="无门店", food_id="lonely", sort_order=0),
        m.FoodSupply(supply_id="withdrawn-vendor", food_id="lonely", vendor_id="unpublished", **COMMON),
        m.FoodSupply(supply_id="withdrawn-supply", food_id="lonely", vendor_id="v1", publish_status="withdrawn", **COMMON),
    ])
    db_session.flush()
    available = get_json(client, "/api/v2/catalog", type="food", has_vendor=True, limit=1)
    assert available["total"] == 1
    assert [(item["item_id"], item["vendor_count"]) for item in available["items"]] == [("food:f1", 1)]
    unavailable = get_json(client, "/api/v2/catalog", type="food", has_vendor=False)
    assert [(item["item_id"], item["vendor_count"]) for item in unavailable["items"]] == [("food:lonely", 0)]
    browse = get_json(client, "/api/v2/catalog", include_vendors=False, has_vendor=True)
    assert browse["total"] == 6 and all(item["item_type"] != "vendor" for item in browse["items"])
    search = get_json(client, "/api/v2/catalog", q="测试店")
    assert [(item["item_id"], item["item_type"]) for item in search["items"]] == [("vendor:v1", "vendor")]


def test_catalog_food_tiers_and_mixed_pagination(client, db_session, imported_data):
    locations = [
        ("park", 114.347, 34.813, "GCJ02"),
        ("tower", 114.3697, 34.8161, "gcj02"),
        ("city", 114.352, 34.781, "gcj02"),  # 鼓楼中心以南约 1446 米
        ("far", 114.352, 34.780, "gcj02"),
        ("other", 114.347, 34.813, "wgs84"),
        ("missing", None, None, "gcj02"),
        ("hidden", 114.347, 34.813, "gcj02"),
    ]
    for key, lon, lat, system in locations:
        db_session.add(m.Place(place_id=key, name=key, place_type="restaurant", longitude=lon, latitude=lat,
                               coordinate_system=system, publish_status="withdrawn" if key == "hidden" else "published",
                               **COMMON))
    foods = {
        "none": ("桶子鸡", []),
        "single": ("炒凉粉", ["tower"]),
        "cold": ("杏仁茶", ["far", "other", "missing", "hidden", "no-place"]),
        "few": ("甲", ["park", "far"]),
        "many": ("乙", ["city", "far", "missing"]),
        "hot": ("丙", ["park", "tower", "park"]),  # 同店多条供应证据只计一次
        "fish": ("鲤鱼焙面", ["tower", "city", "far"]),
        "bun": ("灌汤包", ["park", "other"]),
    }
    for key, (title, _) in foods.items():
        db_session.add(m.Food(food_id=key, name=title, **COMMON))
    db_session.flush()
    for key, *_ in locations:
        db_session.add(m.Vendor(vendor_id=key, place_id=key, **COMMON))
    db_session.add(m.Vendor(vendor_id="no-place", **COMMON))
    db_session.flush()
    for index, (key, (title, vendors)) in enumerate(foods.items()):
        db_session.add(m.CatalogItem(item_id=f"food:{key}", item_type="food", title=title, food_id=key, sort_order=index))
        for i, vendor in enumerate(vendors):
            db_session.add(m.FoodSupply(supply_id=f"{key}-{i}", food_id=key, vendor_id=vendor, **COMMON))
    for item_id, title in (("place:orphan", " 清明上河园 "), ("place:night", "万岁山武侠城")):
        db_session.execute(update(m.CatalogItem).where(m.CatalogItem.item_id == item_id).values(title=title))
    db_session.flush()
    db_session.execute(update(m.CatalogItem).where(m.CatalogItem.item_id == "vendor:v1").values(sort_order=0))
    counts = {key: (total, hot) for key, total, hot in db_session.execute(select(food_vendor_counts()))}
    assert counts["cold"] == (5, 0)
    assert counts["hot"] == (2, 2)
    assert counts["fish"] == (3, 2)

    def order(**params):
        return [item["item_id"] for item in get_json(client, "/api/v2/catalog", **params)["items"]]

    places = ["place:night", "place:orphan", "place:p1"]
    dishes = ["food:bun", "food:fish", "food:hot", "food:many", "food:few", "food:cold",
              "food:single", "food:f1", "food:none"]
    mixed = [places[0], dishes[0], places[1], dishes[1], places[2], *dishes[2:],
             "program:pr1", "program:pr2", "vendor:v1"]
    for params, expected in [({"type": "place"}, places), ({"type": "food"}, dishes), ({}, mixed)]:
        assert order(**params) == expected
        assert [item for offset in range(0, len(expected), 3)
                for item in order(**params, limit=3, offset=offset)] == expected


def test_food_vendor_details_use_s14_rules_and_preserve_evidence(client, db_session, imported_data):
    db_session.get(m.Place, "restaurant").address = "测试地址"
    db_session.get(m.Vendor, "v1").price_band_text = "人均 25 元"
    db_session.get(m.FoodSupply, "supply").planning_note = "依据店名，未见菜单"
    db_session.add_all([
        m.RegularOpeningRule(regular_rule_id="vendor-regular", place_id="restaurant", valid_from=date(2026, 11, 17),
                             opens_time=time(10), closes_time=time(20), **COMMON),
        m.OpeningRule(rule_id="vendor-closed", place_id="restaurant", business_date=date(2026, 11, 18),
                      **{**COMMON, "business_status": "closed"}),
    ])
    db_session.flush()
    supply = get_json(client, "/api/v2/catalog/food:f1", date="2026-11-17")["supplies"][0]
    assert supply["address"] == "测试地址" and supply["price_band_text"] == "人均 25 元"
    assert supply["planning_note"] == "依据店名，未见菜单"
    opening = supply["opening"]["items"][0]
    assert opening["basis"] == "regular" and opening["opens_at"] == "2026-11-17T10:00:00+08:00"
    assert opening["status"]["validation_status"] == "unverified"
    dated = get_json(client, "/api/v2/catalog/food:f1", date="2026-11-18")["supplies"][0]["opening"]
    assert [(row["basis"], row["closed"]) for row in dated["items"]] == [("dated", True)]
    vendor = get_json(client, "/api/v2/catalog/vendor:v1", date="2026-11-18")
    assert vendor["opening"] == dated and vendor["foods"][0]["food_id"] == "f1"


def test_unpublished_date_and_related_facts_are_hidden(client, db_session, imported_data):
    db_session.execute(update(m.ShowSession).where(m.ShowSession.session_id == "s_early").values(publish_status="draft"))
    db_session.execute(update(m.PlaceHighlight).values(publish_status="withdrawn"))
    db_session.execute(update(m.FoodSupply).values(publish_status="draft"))
    sessions = get_json(client, "/api/v2/catalog/program:pr1", date="2026-11-17")["sessions"]
    assert [s["session_id"] for s in sessions["items"]] == ["s_late"]
    assert get_json(client, "/api/v2/catalog/place:p1")["highlights"] == []
    assert get_json(client, "/api/v2/catalog/food:f1")["supplies"] == []


@pytest.mark.parametrize("query", [{"date": "invalid"}, {"date": "2026-02-30"}])
def test_invalid_dates_are_rejected(client, query):
    assert client.get("/api/v2/catalog/program:missing", params=query).status_code == 422


@pytest.mark.parametrize("query", [{"type": "session"}, {"limit": 0}, {"offset": -1}])
def test_invalid_filters_are_rejected(client, query):
    assert client.get("/api/v2/catalog", params=query).status_code == 422


def test_unknown_item_and_legacy_prefix(client):
    response = client.get("/api/v2/catalog/place:missing")
    assert response.status_code == 404 and response.json() == {"detail": "catalog_item_not_found"}
    assert client.get("/api/catalog").status_code == 404


def test_health_reports_database_ok(client):
    assert get_json(client, "/api/v2/health") == {"status": "ok", "database": "ok"}


def test_health_reports_database_unavailable(client):
    class UnavailableSession:
        rolled_back = False

        def execute(self, statement):
            raise OperationalError("SELECT 1", {}, Exception("offline"))

        def rollback(self):
            self.rolled_back = True

    unavailable = UnavailableSession()
    app.dependency_overrides[get_session] = lambda: unavailable
    assert get_json(client, "/api/v2/health") == {"status": "ok", "database": "unavailable"}
    assert unavailable.rolled_back is True
