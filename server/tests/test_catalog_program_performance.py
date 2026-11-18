from datetime import timedelta

from sqlalchemy import event, insert, update

from bianliang.content import models as m, repo
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.show_durations import ShowDurations
from tests.planning_helpers import COMMON, DAY, PlanningCatalog, at

PARK_DETAIL = "/api/v2/catalog/place%3Apark"


def detail(client):
    response = client.get(PARK_DETAIL, params={"date": str(DAY), "include_program_sessions": "true"})
    assert response.status_code == 200, response.text
    return response.json()


def test_dated_detail_matches_full_facts_response_and_estimate_basis(client, db_session, monkeypatch):
    catalog = PlanningCatalog(db_session)
    catalog.place("park")
    catalog.opening("park")
    catalog.place("stage", "stage", "park", catalog=False).name = "水上舞台"
    catalog.place("elsewhere", catalog=False)
    catalog.program("peer", "elsewhere", end="10:43").name = "水上实景演出"
    catalog.program("similar", "stage", end=None)
    catalog.program("recorded", "park", end=None)
    earlier = DAY - timedelta(days=1)
    historical = catalog.show_session("recorded", "10:00", "10:33", day=earlier, stage="park")
    db_session.execute(update(m.FactEvidence).where(m.FactEvidence.object_id == historical.session_id)
                       .values(object_type="show_session"))
    catalog.program("default", "park", end=None).name = "花车巡游"
    catalog.program("given", "park", end="10:25")
    catalog.program("unsourced", "park", end=None)
    catalog.program("invalid-start", "park", end=None)
    invalid_start = db_session.get(m.ShowSession, f"show:invalid-start:{DAY}:10:00")
    invalid_start.admission_deadline = at("10:01")
    outside = catalog.add(m.Source, source_id="outside-window", name="Expired fixture", source_type="fixture",
                          effective_to=at("20:00", earlier))
    db_session.execute(update(m.FactEvidence).where(m.FactEvidence.object_id == f"show:unsourced:{DAY}:10:00")
                       .values(source_id=outside.source_id))

    actual = detail(client)
    optimized = ShowDurations(repo.load_show_duration_facts(db_session))
    reference = ShowDurations(Facts(load_facts(db_session)))
    monkeypatch.setattr(repo, "load_show_duration_facts", lambda session: Facts(load_facts(session)))
    assert actual == detail(client)

    expected = {"similar": (43, "similar_programs"), "recorded": (33, "program_evidence"),
                "default": (15, "type_default"), "given": (25, "session"),
                "unsourced": (None, None), "invalid-start": (None, None)}
    assert {program["program_id"] for program in actual["programs"]} == expected.keys()
    for program in actual["programs"]:
        session, = program["sessions"]
        identity = program["program_id"]
        estimate = optimized.for_session(optimized.facts.rows["program"][identity],
                                         optimized.facts.rows["session"][session["session_id"]], DAY)
        assert estimate == reference.for_session(reference.facts.rows["program"][identity],
                                                 reference.facts.rows["session"][session["session_id"]], DAY)
        assert ((estimate["minutes"], estimate["basis"]) if estimate else (None, None)) == expected[identity]
        assert session["estimated_minutes"] == (expected[identity][0] if session["ends_at"] is None else None)


def test_dated_detail_sql_count_is_constant_from_one_to_450_sessions(client, db_session):
    catalog = PlanningCatalog(db_session)
    catalog.place("park")
    catalog.opening("park")
    program_ids = [f"show-{number:03}" for number in range(150)]
    db_session.execute(insert(m.Program), [{**COMMON, "program_id": identity, "name": identity, "place_id": "park"}
                                           for identity in program_ids])
    db_session.execute(insert(m.CatalogItem), [{"item_id": f"program:{identity}", "item_type": "program",
                                               "program_id": identity, "title": identity} for identity in program_ids])
    sessions = [{**COMMON, "session_id": f"{identity}:{clock}", "program_id": identity,
                 "business_date": DAY, "starts_at": at(clock), "stage_place_id": "park"}
                for identity in program_ids for clock in ("10:00", "11:00", "12:00")]

    def add_sessions(rows):
        db_session.execute(insert(m.ShowSession), rows)
        db_session.execute(insert(m.FactEvidence), [{"object_type": "session", "object_id": row["session_id"],
                                                     "source_id": "planning-fixture"} for row in rows])

    def counted_request():
        count = 0

        def count_query(*args):
            nonlocal count
            count += 1

        connection = db_session.connection()
        event.listen(connection, "before_cursor_execute", count_query)
        try:
            result = detail(client)
        finally:
            event.remove(connection, "before_cursor_execute", count_query)
        assert len(result["programs"]) == 150
        return count, [session for program in result["programs"] for session in program["sessions"]]

    add_sessions(sessions[:1])
    small_count, small = counted_request()
    add_sessions(sessions[1:])
    large_count, large = counted_request()
    assert len(small) == 1 and len(large) == 450
    assert {session["estimated_minutes"] for session in large} == {20}
    assert small_count == large_count <= 16
