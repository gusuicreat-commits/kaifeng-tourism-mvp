import pytest
from pydantic import ValidationError

from bianliang.requirements.fields import Endpoint

POINT = {"lon": 114.35, "lat": 34.8, "coordinate_system": "gcj02"}


@pytest.mark.parametrize("fields", [
    {"source": "catalog", "place_id": "fu", "coordinate_system": "unknown"},
    {"source": "amap_poi", "poi_id": "station", "address": "测试地址", **POINT},
    {"source": "map_pick", **POINT},
    {"place_id": "fu", "coordinate_system": "unknown"},
    {**POINT, "coordinate_system": "wgs84"},
    {"coordinate_system": "unknown", "source": None},
])
def test_valid_endpoint_sources_and_legacy_values(fields):
    endpoint = Endpoint.model_validate({"label": "测试地点", **fields})
    assert endpoint.label == "测试地点"
    assert Endpoint.model_validate(endpoint.model_dump(mode="json")) == endpoint
    for field in ("address", "poi_id", "source"):
        if fields.get(field) is None:
            assert field not in endpoint.model_dump(mode="json")
        else:
            assert endpoint.model_dump(mode="json")[field] == fields[field]


@pytest.mark.parametrize(("fields", "error"), [
    ({"source": "catalog", "coordinate_system": "unknown"}, "endpoint_requires_place_id"),
    ({"source": "amap_poi", **POINT}, "endpoint_requires_poi_id"),
    ({"source": "amap_poi", "poi_id": "station", "coordinate_system": "gcj02"}, "endpoint_requires_gcj02"),
    ({"source": "amap_poi", "poi_id": "station", **POINT, "coordinate_system": "wgs84"}, "endpoint_requires_gcj02"),
    ({"source": "map_pick", **POINT, "coordinate_system": "unknown"}, "endpoint_requires_gcj02"),
    ({"source": "map_pick", "lon": 114.35, "coordinate_system": "gcj02"}, "coordinates_need_pair"),
])
def test_endpoint_requires_fields_appropriate_to_its_source(fields, error):
    with pytest.raises(ValidationError) as caught:
        Endpoint.model_validate({"label": "测试地点", **fields})
    assert caught.value.errors()[0]["type"] == error
