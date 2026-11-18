import json
from pathlib import Path

import pytest

from bianliang.providers.flyai import COORDINATE_BASIS, cli_outcome


@pytest.fixture
def sample():
    path = Path(__file__).parent / "fixtures/flyai_sample_20261118.json"
    return json.loads(path.read_text(encoding="utf-8"))


def outcome(payload, returncode=0):
    return cli_outcome(json.dumps(payload, ensure_ascii=False).encode(), returncode)


def test_real_cli_sample_keeps_all_three_hotels(sample):
    result = outcome(sample)
    assert result.status == "ok" and result.error is None
    data = result.data
    assert data["dropped"] == 0 and data["price_basis"] == "display_reference"
    assert data["booked"] is False and data["occupancy_verified"] is False
    hotels = data["hotels"]
    assert [hotel["hotel_id"] for hotel in hotels] == ["flyai:76046703", "flyai:76623032", "flyai:90812216"]
    assert [hotel["price_minor"] for hotel in hotels] == [13300, 8100, 10200]
    assert [hotel["price_display"] for hotel in hotels] == ["¥133", "¥81", "¥102"]
    assert all(hotel["price_basis"] == "display_reference" for hotel in hotels)
    assert all(hotel["rating"] is None for hotel in hotels)
    assert [hotel["location"] for hotel in hotels] == [
        {"lon": 114.344236, "lat": 34.794937, "coordinate_system": "gcj02"},
        {"lon": 114.289212, "lat": 34.786692, "coordinate_system": "gcj02"},
        {"lon": 114.327637, "lat": 34.79662, "coordinate_system": "gcj02"},
    ]
    assert all(hotel["coordinate_basis"] == COORDINATE_BASIS for hotel in hotels)
    assert [hotel["name"] for hotel in hotels] == [row["name"] for row in sample["data"]["itemList"]]
    assert [hotel["address"] for hotel in hotels] == [row["address"] for row in sample["data"]["itemList"]]


@pytest.mark.parametrize("field", ["status", "code", "statusCode"])
@pytest.mark.parametrize("code,status,retryable", [
    (0, "ok", False), ("200", "ok", False), (429, "rate_limited", True),
    (503, "unavailable", True), (400, "upstream_error", False), (None, "upstream_error", False),
])
def test_cli_status_fields_share_error_classification(sample, field, code, status, retryable):
    sample.pop("status")
    sample[field] = code
    result = outcome(sample)
    assert result.status == status
    if status != "ok":
        assert result.data is None and result.error.retryable is retryable


def test_success_status_does_not_hide_process_failure(sample):
    result = outcome(sample, returncode=1)
    assert result.status == "upstream_error" and result.data is None


def test_only_explicit_per_night_price_is_a_quote(sample):
    hotel = sample["data"]["itemList"][0]
    hotel.update(priceBasis="room_night", coordinateSystem="GCJ-02", star="4", detailUrl="https://hotel.fliggy.com/test")
    row = outcome(sample).data["hotels"][0]
    assert row["price_basis"] == "room_night" and row["location"]["coordinate_system"] == "gcj02"
    assert row["stars"] == 4 and row["booking_url"] == "https://hotel.fliggy.com/test"
    hotel.update(price="¥133起", detailUrl="javascript:alert(1)")
    row = outcome(sample).data["hotels"][0]
    assert row["price_basis"] == "display_reference" and "booking_url" not in row


def test_explicit_other_coordinate_system_is_not_relabelled(sample):
    hotel = sample["data"]["itemList"][0]
    hotel["coordinateSystem"] = "WGS-84"
    row = outcome(sample).data["hotels"][0]
    assert row["location"]["coordinate_system"] == "wgs84" and "coordinate_basis" not in row
    hotel["coordinateSystem"] = "BD-09"
    row = outcome(sample).data["hotels"][0]
    assert row["location"] is None and "coordinate_basis" not in row


@pytest.mark.parametrize("display,expected", [
    ("¥133起", 13300), ("￥133.50起/晚", 13350), (" 133.05 元起 ", 13305),
    ("询价", None), ("", None), ("¥133.555", None), ("-133", None),
])
def test_display_price_suffixes_and_unparseable_text(sample, display, expected):
    sample["data"]["itemList"][0]["price"] = display
    result = outcome(sample)
    assert result.status == "ok" and result.data["price_basis"] == "display_reference"
    hotel = result.data["hotels"][0]
    assert hotel["price_minor"] == expected
    assert hotel["price_display"] == display
    assert hotel.get("price_basis") == ("display_reference" if expected is not None else None)


@pytest.mark.parametrize("field,value,normalized", [
    ("price", {"amount": 133}, "price_minor"), ("price", False, "price_minor"),
    ("address", [], "address"), ("rate", "unrated", "rating"), ("rate", {}, "rating"),
    ("rate", True, "rating"), ("rate", "NaN", "rating"), ("rate", -1, "rating"),
    ("latitude", "invalid", "location"), ("longitude", {}, "location"),
    ("longitude", True, "location"), ("longitude", "NaN", "location"),
    ("latitude", "Infinity", "location"), ("longitude", 181, "location"),
    ("latitude", -91, "location"),
])
def test_malformed_optional_field_does_not_discard_any_hotels(sample, field, value, normalized):
    sample["data"]["itemList"][0][field] = value
    result = outcome(sample)
    assert result.status == "ok" and result.data["dropped"] == 0
    hotels = result.data["hotels"]
    assert len(hotels) == 3 and hotels[0][normalized] is None
    assert [hotel["price_minor"] for hotel in hotels[1:]] == [8100, 10200]
    if field != "price":
        assert hotels[0]["price_minor"] == 13300


def test_missing_optional_fields_keep_hotel(sample):
    sample["data"]["itemList"][0] = {"shId": "76046703", "name": "Sample hotel"}
    result = outcome(sample)
    assert result.status == "ok" and result.data["dropped"] == 0
    hotel = result.data["hotels"][0]
    assert hotel == {"hotel_id": "flyai:76046703", "name": "Sample hotel", "address": None,
                     "price_display": None, "price_minor": None, "rating": None, "location": None}


@pytest.mark.parametrize("rate,expected", [(4.8, 4.8), ("4.6", 4.6), (0, 0)])
def test_valid_ratings_are_preserved(sample, rate, expected):
    sample["data"]["itemList"][0]["rate"] = rate
    result = outcome(sample)
    assert result.status == "ok" and result.data["hotels"][0]["rating"] == expected


def test_invalid_required_fields_drop_only_the_affected_rows(sample):
    invalid = [None, [], {}, {"shId": "123"}, {"name": "Sample hotel"}]
    invalid += [{"shId": value, "name": "Sample hotel"} for value in (None, True, {}, "", " ")]
    invalid += [{"shId": "123", "name": value} for value in (None, 123, [], "", " ")]
    sample["data"]["itemList"][1:1] = invalid
    result = outcome(sample)
    assert result.status == "ok" and result.data["dropped"] == len(invalid)
    assert [hotel["hotel_id"] for hotel in result.data["hotels"]] == [
        "flyai:76046703", "flyai:76623032", "flyai:90812216"]


def test_all_rows_invalid_is_invalid_response(sample):
    sample["data"]["itemList"] = [None, {"shId": "123"}, {"name": "Sample hotel"}]
    result = outcome(sample)
    assert result.status == "invalid_response" and result.data is None
    assert result.error.code == "invalid_hotels"


def test_empty_item_list_is_empty(sample):
    sample["data"]["itemList"] = []
    result = outcome(sample)
    assert result.status == "empty" and result.data is None and result.error is None


@pytest.mark.parametrize("rows", [None, {}, "invalid"])
def test_malformed_item_list_is_invalid_response(sample, rows):
    sample["data"]["itemList"] = rows
    result = outcome(sample)
    assert result.status == "invalid_response" and result.data is None
