from datetime import date, datetime, time

import pytest
from sqlalchemy import text

from bianliang.content import models as m
from tests.planning_helpers import PlanningCatalog
from tests.test_catalog import get_json


PATH = "/api/v2/catalog/place:park/stages"


@pytest.fixture
def stage_catalog(db_session):
    catalog = PlanningCatalog(db_session)
    catalog.place("park")
    catalog.place("other-park")
    catalog.place("annex", parent="park", catalog=False)
    catalog.place("courtyard", parent="annex", catalog=False)
    for stage_id, name in (("stage-a", "Beta"), ("stage-b", "Beta"), ("stage-z", "Alpha")):
        catalog.place(stage_id, "stage", "park", catalog=False).name = name
    return catalog


def test_stage_history_deduplicates_and_orders_by_name_then_id(client, db_session, stage_catalog):
    for program_id, name, location in (("magic", "Magic", "park"), ("other-magic", "Magic", "courtyard"),
                                       ("wizard", "Amazing", "courtyard")):
        stage_catalog.add(m.Program, program_id=program_id, name=name, place_id=location, stage_name="Unused name")
    for item_id, program_id, status in (("program:magic-z", "magic", "published"),
                                        ("program:magic-a", "magic", "published"),
                                        ("program:magic-0", "magic", "draft"),
                                        ("program:other-magic", "other-magic", "withdrawn")):
        db_session.add(m.CatalogItem(item_id=item_id, item_type="program", program_id=program_id,
                                     title="Catalog title", publish_status=status))
    for stage, program, day, start in (("stage-a", "magic", 27, "10:00"),
                                       ("stage-a", "magic", 27, "11:00"),
                                       ("stage-a", "magic", 25, "10:00"),
                                       ("stage-z", "magic", 26, "10:00"),
                                       ("stage-z", "magic", 23, "10:00"),
                                       ("stage-a", "other-magic", 25, "10:00"),
                                       ("stage-a", "wizard", 25, "10:00"),
                                       ("stage-b", "other-magic", 25, "11:00")):
        stage_catalog.show_session(program, start, None, day=date(2026, 10, day), stage=stage)

    magic = {"program_id": "magic", "name": "Magic", "item_id": "program:magic-a", "basis": "dated"}
    other_magic = {"program_id": "other-magic", "name": "Magic", "item_id": None,
                   "seen_on": "2026-10-25", "basis": "dated"}
    wizard = {"program_id": "wizard", "name": "Amazing", "item_id": None,
              "seen_on": "2026-10-25", "basis": "dated"}
    assert get_json(client, PATH) == {"place_id": "park", "stages": [
        {"stage_place_id": "stage-z", "stage_name": "Alpha", "programs": [{**magic, "seen_on": "2026-10-26"}]},
        {"stage_place_id": "stage-a", "stage_name": "Beta",
         "programs": [wizard, {**magic, "seen_on": "2026-10-27"}, other_magic]},
        {"stage_place_id": "stage-b", "stage_name": "Beta", "programs": [other_magic]},
    ]}


def test_stage_history_filters_sessions_stages_and_programs(client, stage_catalog):
    stage_catalog.place("hidden-stage", "stage", "park", catalog=False).publish_status = "draft"
    stage_catalog.add(m.Program, program_id="park-show", name="Park show", place_id="park", stage_name="Unused name")
    stage_catalog.add(m.Program, program_id="draft-show", name="Draft show", place_id="park", publish_status="draft")
    stage_catalog.add(m.Program, program_id="outside-show", name="Outside show", place_id="other-park")
    for status in ("cancelled", "superseded", "closed"):
        stage_catalog.show_session("park-show", "10:00", None, stage="stage-a", identity=status).business_status = status
    stage_catalog.show_session("park-show", "11:00", None, stage="stage-a").publish_status = "draft"
    stage_catalog.show_session("park-show", "12:00", None, stage="hidden-stage")
    stage_catalog.show_session("park-show", "13:00", None, stage=None)
    stage_catalog.show_session("draft-show", "10:00", None, stage="stage-a")
    stage_catalog.show_session("outside-show", "10:00", None, stage="stage-a")
    add_regular_session(stage_catalog, "draft", "2026-11-30T20:00:00+00:00", publish_status="draft")
    add_regular_session(stage_catalog, "hidden", "2026-11-30T20:00:00+00:00", stage="hidden-stage")
    add_regular_session(stage_catalog, "no-stage", "2026-11-30T20:00:00+00:00", stage=None)

    assert get_json(client, PATH) == {"place_id": "park", "stages": []}


def add_regular_session(catalog, identity, observed_at, *, stage="stage-a", **fields):
    return catalog.add(m.RegularShowSession, regular_rule_id=identity, program_id="park-show",
                       stage_place_id=stage, source_id="planning-fixture", starts_time=time(18),
                       valid_from=date(2026, 11, 1), valid_to=date(2026, 11, 25),
                       observed_at=datetime.fromisoformat(observed_at) if observed_at else None, **fields)


@pytest.mark.parametrize(("business_date", "expected_date", "basis"), [
    (None, "2026-11-28", "regular"),
    (date(2026, 11, 27), "2026-11-28", "regular"),
    (date(2026, 11, 28), "2026-11-28", "dated"),
    (date(2026, 11, 29), "2026-11-29", "dated"),
])
def test_stage_history_compares_daily_and_shanghai_observation_dates(
    client, db_session, stage_catalog, business_date, expected_date, basis,
):
    db_session.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    stage_catalog.add(m.Program, program_id="park-show", name="Park show", place_id="park")
    add_regular_session(stage_catalog, "recent", "2026-11-27T16:30:00+00:00")
    add_regular_session(stage_catalog, "older", "2026-11-27T15:30:00+00:00")
    if business_date is not None:
        stage_catalog.show_session("park-show", "01:00", None, day=business_date, stage="stage-a")

    assert get_json(client, PATH)["stages"][0]["programs"] == [
        {"program_id": "park-show", "name": "Park show", "item_id": None, "seen_on": expected_date, "basis": basis},
    ]


def test_stage_history_preserves_missing_observation_date(client, stage_catalog):
    stage_catalog.add(m.Program, program_id="park-show", name="Park show", place_id="park")
    add_regular_session(stage_catalog, "no-observation", None)
    add_regular_session(stage_catalog, "no-observation-with-dated", None, stage="stage-b")
    stage_catalog.show_session("park-show", "10:00", None, day=date(2026, 10, 27), stage="stage-b")

    stages = get_json(client, PATH)["stages"]
    assert [(stage["programs"][0]["seen_on"], stage["programs"][0]["basis"]) for stage in stages] == [
        (None, "regular"), ("2026-10-27", "dated"),
    ]


def test_stage_history_catalog_visibility_and_type(client, db_session, stage_catalog):
    stage_catalog.place("unpublished-park").publish_status = "withdrawn"
    stage_catalog.place("unpublished-item")
    db_session.get(m.CatalogItem, "place:unpublished-item").publish_status = "draft"
    stage_catalog.program("park-show", "stage-a")

    for item_id in ("place:missing", "program:park-show", "place:unpublished-park", "place:unpublished-item"):
        response = client.get(f"/api/v2/catalog/{item_id}/stages")
        assert response.status_code == 404
        assert response.json() == {"detail": "catalog_item_not_found"}
