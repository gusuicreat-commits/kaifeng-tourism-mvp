from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from bianliang.content.models import PriceRule
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.models import PlanningInputSnapshot
from bianliang.jobs.worker import Worker
from bianliang.planning.handler import make_handler
from bianliang.planning.replan import freeze_context
from bianliang.planning.transfers import TAXI_WAIT_MIN, Estimate, FixtureTransferProvider
from bianliang.workspace.models import Trip
from tests.itinerary_helpers import confirm_body
from tests.jobs_helpers import JOBS, create_job
from tests.planning_helpers import document
from tests.s3_helpers import change, patch
from tests.test_workspace import BASE, OWNER, confirm as confirm_interests, create_trip, put_item, read_trip


ITEM = "place:otherpark"
CANDIDATES = "/api/v2/candidates"
OTHER_OWNER = {"X-BL-Owner": "not-the-traveller"}


def _amap_estimate(walk_minutes, taxi_fare):
    taxi_ref, walk_ref = str(uuid4()), str(uuid4())
    modes = {
        "taxi": {"minutes": 5, "distance_m": 1200, "source_ref": taxi_ref,
                 "cost": {"amount_minor": taxi_fare, "known": True, "unit": "vehicle"}},
        "walk": {"minutes": walk_minutes, "distance_m": 1200, "source_ref": walk_ref,
                 "cost": {"amount_minor": 0, "known": True, "unit": "person"}},
    }
    return Estimate(5 + TAXI_WAIT_MIN, "taxi", {"provider": "amap", "snapshot_id": taxi_ref,
                    "taxi_wait_min": TAXI_WAIT_MIN, "departure_time": "09:00", "modes": modes})


def _read(client, candidate_id):
    response = client.get(f"{CANDIDATES}/{candidate_id}", headers=OWNER)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def time_and_money_candidates(client, db_session, planning_catalog, planning_sessions, request):
    planning_catalog.add(PriceRule, price_rule_id="price:otherpark", object_type="place", object_id="otherpark",
                         amount_minor=0, unit="person")
    trip = put_item(client, create_trip(client), ITEM, priority="must")
    trip = confirm_interests(client, trip)["trip"]
    doc = document(transport_modes=["walk", "taxi"])
    changes = [change(field, cond["value"], state=cond["state"])
               for field, cond in doc.items() if cond["state"] != "unset"]
    if getattr(request, "param", None) == "ticket_budget":
        changes.append(change("budget", {"amount_minor": 1000, "currency": "CNY", "per": "group", "period": "trip",
                                          "mode": "total", "categories": ["tickets"]}, strength="hard"))
    patch(client, trip, changes)
    job = create_job(client, trip)
    provider = FixtureTransferProvider({
        ("place:start", ITEM): _amap_estimate(20, 3500),
        (ITEM, "place:end"): _amap_estimate(30, 2500),
    }, default_minutes=5)
    handlers = HandlerRegistry()
    handlers.register("plan", make_handler(provider=provider))
    assert Worker(planning_sessions, handlers=handlers).run_once(job_id=UUID(job["job_id"]))
    db_session.expire_all()

    response = client.get(f"{JOBS}/{job['job_id']}", headers=OWNER)
    assert response.status_code == 200, response.text
    job = response.json()
    assert (job["status"], job["business_result"]) == ("succeeded", "feasible"), job
    default = _read(client, job["result_ref"]["candidate_id"])
    assert default["confirmable"] and len(default["tradeoff_options"]) == 1, default["tradeoff_options"]
    money = _read(client, default["tradeoff_options"][0]["candidate_id"])
    assert money["confirmable"]
    return trip, default, money


def _route(day):
    return [(leg["estimate"]["mode"], leg["estimate"]["minutes"]) for leg in day["transfers"]]


def _confirm_body(candidate):
    return confirm_body(SimpleNamespace(candidate_id=candidate["candidate_id"]))


@pytest.mark.parametrize("time_and_money_candidates", [None, "ticket_budget"], indirect=True)
def test_owner_can_preview_and_confirm_only_the_chosen_money_candidate(client, db_session, time_and_money_candidates):
    trip, default, money = time_and_money_candidates
    trip_path = f"{BASE}/{trip['trip_id']}"
    assert (default["variant"], money["variant"]) == ("default", "money")
    assert default["candidate_id"] != money["candidate_id"]
    assert default["input_snapshot_id"] == money["input_snapshot_id"]
    assert default["coverage"] == money["coverage"]
    assert default["coverage"]["play"]["covered_items"] == [ITEM]
    assert default["meals"] == money["meals"]
    assert _route(default["day"]) == [("taxi", 10), ("taxi", 10)]
    assert _route(money["day"]) == [("walk", 20), ("walk", 30)]
    assert (default["costs"]["known_total_minor"], money["costs"]["known_total_minor"]) == (6000, 0)
    assert default["costs"]["unknown_count"] == money["costs"]["unknown_count"] == 0
    assert [row["name"] for row in money["stage_report"]][:2] == ["known_cost", "route_cost"]
    for source, target, kind, text in (
        (default, money, "money", "已知费用少约 60 元，路上和等候合计多约 30 分钟，多走约 2400 米"),
        (money, default, "default", "路上和等候合计少约 30 分钟，少走约 2400 米，已知费用多约 60 元"),
    ):
        (option,) = source["tradeoff_options"]
        assert option["candidate_id"] == target["candidate_id"] and option["kind"] == kind
        assert text in option["summary"]
        assert "transfer_overrides" not in source
    snapshot = db_session.get(PlanningInputSnapshot, UUID(money["input_snapshot_id"]))
    frozen_legs = [row for row in snapshot.fact_snapshot["transfers"] if ITEM in (row["from_loc"], row["to_loc"])]
    assert len(frozen_legs) == 2 and all(row["mode"] == "taxi" for row in frozen_legs)

    confirm_path = f"{trip_path}/itinerary/confirm"
    body = _confirm_body(money)
    for headers, status in (({}, 401), (OTHER_OWNER, 404)):
        assert client.get(f"{CANDIDATES}/{money['candidate_id']}", headers=headers).status_code == status
        assert client.post(confirm_path, headers=headers, json=body).status_code == status
    assert read_trip(client, trip)["current_itinerary_version_id"] is None

    response = client.post(confirm_path, headers=OWNER, json=body)
    assert response.status_code == 201, response.text
    version = response.json()["itinerary_version"]
    assert version["version_no"] == 1 and version["source_candidate_id"] == money["candidate_id"]
    assert version["content"]["days"] == money["days"] and version["content"]["costs"] == money["costs"]
    assert read_trip(client, trip)["current_itinerary_version_id"] == version["itinerary_version_id"]
    db_session.expire_all()
    context = freeze_context(db_session, db_session.get(Trip, UUID(trip["trip_id"])), {"dates": [money["day"]["date"]]})
    for transfers in (context["base_preparation"]["transfers"], context["base_preparation"]["planner_input"]["transfers"]):
        selected = {(row["from_loc"], row["to_loc"]): row["mode"] for row in transfers}
        assert selected["place:start", ITEM] == selected[ITEM, "place:end"] == "walk"
    old = _read(client, default["candidate_id"])
    assert old["status"] == "superseded" and not old["confirmable"] and not old["tradeoff_options"]
    assert _read(client, money["candidate_id"])["status"] == "confirmed"
    denied = client.post(confirm_path, headers=OWNER, json=_confirm_body(default))
    assert (denied.status_code, denied.json()["detail"]) == (409, "candidate_not_current")


def test_changed_inputs_disable_links_and_confirmation_of_both_candidates(client, time_and_money_candidates):
    trip, default, money = time_and_money_candidates
    patch(client, trip, [change("pace", "relaxed")])
    for previous in (default, money):
        current = _read(client, previous["candidate_id"])
        assert not current["is_current_input"] and not current["confirmable"] and not current["tradeoff_options"]
        response = client.post(f"{BASE}/{trip['trip_id']}/itinerary/confirm", headers=OWNER,
                               json=_confirm_body(previous))
        assert (response.status_code, response.json()["detail"]) == (409, "inputs_changed")
    assert read_trip(client, trip)["current_itinerary_version_id"] is None
