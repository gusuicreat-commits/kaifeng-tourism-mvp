from copy import deepcopy
from datetime import timedelta
import json
import subprocess
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select

from bianliang.itinerary.models import ConfirmationReceipt, ItineraryVersion
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.models import PlanningInputSnapshot, PlanningJob
from bianliang.jobs.worker import Worker
from bianliang.planning.handler import make_handler
from bianliang.planning.models import CandidatePlan
from bianliang.providers.models import ProviderSnapshot
from bianliang.providers.service import ProviderService
from bianliang.providers.snapshots import SnapshotStore
from tests.itinerary_helpers import confirm_body, generate
from tests.maintenance_helpers import import_records, maintainer, publish, validate
from tests.planning_helpers import DAY, enqueue
from tests.provider_helpers import PROVIDER_NOW, fake_cli, hotels_payload, invoke, settings, success_response
from tests.test_providers_planning import locate_catalog
from tests.test_workspace import OWNER


@pytest.mark.parametrize("provider", ["amap", "qweather", "flyai"])
@pytest.mark.parametrize("failure,status", [("5xx", "unavailable"), ("timeout", "timeout"), ("429", "rate_limited")])
def test_provider_failure_planning_has_only_evidence_no_fallback_data(
        planning_sessions, db_session, tmp_path, monkeypatch, provider, failure, status):
    locate_catalog(db_session)
    calls = []

    def transport(request):
        calls.append(request)
        target = ("flyai" if request.url.host == "flyai.example.test" else
                  "qweather" if request.url.host == "weather.example.test" else "amap")
        if target != provider:
            return success_response(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("injected timeout", request=request)
        return httpx.Response(503 if failure == "5xx" else 429)

    with httpx.Client(transport=httpx.MockTransport(transport)) as http:
        store = SnapshotStore(session=db_session, now=lambda: PROVIDER_NOW)
        service = ProviderService(store, settings=settings(fake_cli(tmp_path)), client=http)

        def cli_runner(args, **kwargs):
            # The production adapter consumes CLI output; this boundary double models its upstream response.
            try:
                response = http.get("https://flyai.example.test/search-hotel")
            except httpx.TimeoutException:
                raise subprocess.TimeoutExpired(args, kwargs["timeout"]) from None
            return subprocess.CompletedProcess(args, 1, json.dumps({"code": response.status_code}).encode(), b"")

        service.flyai.runner = cli_runner
        if provider == "flyai":
            unavailable = invoke(service, "hotels")
            assert unavailable.status == status and unavailable.data is None and unavailable.error.retryable
        hotel_queries = sum(request.url.host == "flyai.example.test" for request in calls)
        with planning_sessions.begin() as session:
            job = enqueue(session, [("place:park", "must")])
        # Planning owns its failures through the trip, as the real handler's store does.
        store.trip_id = job.trip_id
        monkeypatch.setattr("bianliang.planning.handler.ProviderService", lambda *args, **kwargs: service)
        monkeypatch.setenv("AMAP_WEB_SERVICE_KEY", "acceptance-placeholder")
        handlers = HandlerRegistry()
        handlers.register("plan", make_handler())
        assert Worker(planning_sessions, handlers=handlers).run_once(job_id=job.job_id)
        assert sum(request.url.host == "flyai.example.test" for request in calls) == hotel_queries

    with planning_sessions() as session:
        saved = session.get(PlanningJob, job.job_id)
        snapshot = session.get(PlanningInputSnapshot, job.input_snapshot_id).fact_snapshot
        candidates = list(session.scalars(select(CandidatePlan).where(CandidatePlan.job_id == job.job_id)))
        assert saved.status == "succeeded", saved.error
        failed = list(session.scalars(select(ProviderSnapshot).where(ProviderSnapshot.provider == provider)))
        assert failed and all(row.status == status and row.data is None and row.valid_until is None for row in failed)
        if provider == "amap":
            assert saved.business_result == "need_facts" and not candidates and not snapshot["transfers"]
            gaps = [row for row in snapshot["gaps"] if row["field"] == "transfer"]
            assert gaps and all(row["requirement"] == "blocking" for row in gaps)
            assert all(status in [item["status"] for item in row["source_ref"]["failures"]] for row in gaps)
        else:
            assert saved.business_result == "feasible" and len(candidates) == 1
            candidate = candidates[0]
            assert candidate.status == "confirmable"
            assert any("place:park" in activity["satisfies_items"] for activity in candidate.day["activities"])
            assert not any(activity["kind"] == "lodging" for activity in candidate.day["activities"])
            if provider == "qweather":
                assert candidate.weather[0]["status"] == status and candidate.weather[0]["data"] is None
                assert any(row["code"] == "weather_unavailable" and row["detail"] for row in candidate.assumptions)
            for leg in snapshot["transfers"]:
                assert "fixture" not in json.dumps(leg["source_ref"])
                ref = leg["source_ref"]["snapshot_id"]
                assert session.get(ProviderSnapshot, UUID(ref)).status == "ok"


@pytest.mark.parametrize("capability", ["walk", "weather", "hotels"])
def test_expired_provider_snapshot_is_never_reused_on_upstream_failure(db_session, tmp_path, capability):
    now = [PROVIDER_NOW]
    store = SnapshotStore(session=db_session, now=lambda: now[0])
    failed = [False]

    def transport(request):
        if failed[0]:
            return httpx.Response(503)
        return httpx.Response(200, json=hotels_payload()) if request.url.host == "flyai.example.test" else success_response(request)

    with httpx.Client(transport=httpx.MockTransport(transport)) as http:
        service = ProviderService(store, settings=settings(fake_cli(tmp_path)), client=http)
        if capability == "hotels":
            def runner(args, **kwargs):
                response = http.get("https://flyai.example.test/search-hotel")
                payload = {"code": response.status_code} if response.is_error else response.json()
                return subprocess.CompletedProcess(args, int(response.is_error), json.dumps(payload).encode(), b"")

            service.flyai.runner = runner
        first = invoke(service, capability)
        assert first.status == "ok" and not first.from_cache
        assert invoke(service, capability).from_cache
        original = deepcopy(first.model_dump(mode="json"))
        now[0] = first.valid_until + timedelta(microseconds=1)
        failed[0] = True
        unavailable = invoke(service, capability)
        assert unavailable.status == "unavailable" and not unavailable.from_cache and unavailable.data is None
        assert unavailable.snapshot_id != first.snapshot_id and unavailable.valid_until is None
        assert store.fields(db_session.get(ProviderSnapshot, first.snapshot_id))["data"] == first.data
        assert first.model_dump(mode="json") == original
        assert db_session.scalar(select(func.count()).select_from(ProviderSnapshot)) == 2


def test_withdrawn_fact_refuses_old_candidate_without_changing_formal_version(
        client, planning_sessions, db_session, maintainer):
    first = generate(planning_sessions)
    db_session.commit()
    path = f"/api/v2/trips/{first.trip_id}"
    result = client.post(path + "/itinerary/confirm", headers=OWNER, json=confirm_body(first))
    assert result.status_code == 201, result.text
    formal_id = result.json()["itinerary_version"]["itinerary_version_id"]
    second = generate(planning_sessions, trip_id=first.trip_id)
    db_session.commit()
    before = client.get(f"/api/v2/candidates/{second.candidate_id}", headers=OWNER).json()
    assert before["confirmable"]
    publish(client, validate(client, import_records(client, "place", [{
        "object_id": "park", "operation": "withdraw", "base_revision": 1, "payload": {}}])))
    response = client.post(path + "/itinerary/confirm", headers=OWNER,
                           json=confirm_body(second, base=formal_id))
    assert response.status_code == 409 and response.json()["detail"] == "facts_changed"
    after = client.get(f"/api/v2/candidates/{second.candidate_id}", headers=OWNER).json()
    assert after["day"] == before["day"] and after["review"] == before["review"]
    assert client.get(path, headers=OWNER).json()["current_itinerary_version_id"] == formal_id
    for model in (ItineraryVersion, ConfirmationReceipt):
        assert db_session.scalar(select(func.count()).select_from(model)) == 1
