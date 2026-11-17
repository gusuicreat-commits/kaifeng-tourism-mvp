from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from bianliang.requirements.errors import RequirementError
from bianliang.requirements.models import Question
from bianliang.requirements.schemas import AlreadyAnswered
from bianliang.requirements.service import ask_question
from tests.s3_helpers import BUDGET, change, patch, requirements
from tests.test_workspace import BASE, OWNER


def ask(db_session, trip, fields):
    result = ask_question(db_session, UUID(trip["trip_id"]), fields, {"title": "补充条件", "options": ["unknown"]})
    db_session.commit()
    return result


def answer(client, question, answers, revision, status=200, headers=None):
    response = client.post(f"/api/v2/questions/{question.question_id}/answers", headers=headers or OWNER,
                           json={"expected_revision": revision, "answers": answers})
    assert response.status_code == status, response.text
    return response.json()


def list_cards(client, trip, status="open"):
    response = client.get(f"{BASE}/{trip['trip_id']}/questions", headers=OWNER, params={"status": status})
    assert response.status_code == 200, response.text
    return response.json()["questions"]


def test_already_answered_fields_are_not_asked_and_partial_fields_are_narrowed(client, s3_trip, db_session):
    patch(client, s3_trip, [change("party", {"size": 2}), change("budget", state="unlimited")])
    result = ask(db_session, s3_trip, ["party", "budget"])
    assert isinstance(result, AlreadyAnswered)
    assert db_session.scalar(select(func.count()).select_from(Question)) == 0
    question = ask(db_session, s3_trip, ["party", "budget", "transport_modes", "transport_modes"])
    assert question.fields == ["transport_modes"] and question.asked_at_revision == 1
    duplicate = ask(db_session, s3_trip, ["transport_modes", "party"])
    assert duplicate.question_id == question.question_id
    assert db_session.scalar(select(func.count()).select_from(Question)) == 1
    assert list_cards(client, s3_trip)[0]["card"] == {"title": "补充条件", "options": ["unknown"]}
    view = requirements(client, s3_trip)
    assert str(question.question_id) == view["open_questions"][0]["question_id"]
    assert client.get(f"{BASE}/{s3_trip['trip_id']}", headers=OWNER).json()["requirements"]["open_questions"] == view["open_questions"]


def test_same_field_group_in_different_order_reuses_question(db_session, s3_trip):
    first = ask(db_session, s3_trip, ["party", "transport_modes"])
    second = ask(db_session, s3_trip, ["transport_modes", "party"])
    assert first.question_id == second.question_id


@pytest.mark.parametrize("fields", [[], ["unregistered"], ["party", "unregistered"]])
def test_unknown_question_fields_are_rejected_without_writing(db_session, s3_trip, fields):
    with pytest.raises(RequirementError, match="unknown_field"):
        ask(db_session, s3_trip, fields)
    assert db_session.scalar(select(func.count()).select_from(Question)) == 0


def test_card_answers_use_same_partial_revision_logic_and_server_provenance(client, s3_trip, db_session):
    question = ask(db_session, s3_trip, ["party", "transport_modes"])
    result = answer(client, question, [{"field": "party", "state": "value", "value": {"size": 2}},
                                     {"field": "budget", "state": "value", "value": BUDGET}], 0)
    assert result["revision"] == 1 and result["rejected"][0]["reason"] == "field_not_in_question"
    assert result["fields"]["party"]["provenance"] == {"channel": "card", "question_id": str(question.question_id)}
    assert result["fields"]["budget"]["state"] == "unset"
    assert len(list_cards(client, s3_trip)) == 1
    result = answer(client, question, [{"field": "transport_modes", "state": "value", "value": ["walk"]}], 1)
    assert result["revision"] == 2 and list_cards(client, s3_trip) == []
    db_session.refresh(question)
    assert question.status == "answered" and question.answered_revision == 2
    assert list_cards(client, s3_trip, "answered")[0]["answered_revision"] == 2
    assert answer(client, question, [], 2, status=409) == {"detail": "question_not_open", "status": "answered"}


def test_partial_answer_remains_open_until_every_original_field_is_clear(client, s3_trip, db_session):
    question = ask(db_session, s3_trip, ["party", "budget"])
    answer(client, question, [{"field": "party", "state": "value", "value": {"size": 2}}], 0)
    assert list_cards(client, s3_trip)[0]["status"] == "open"
    answer(client, question, [{"field": "budget", "state": "unlimited"}], 1)
    db_session.refresh(question)
    assert question.status == "answered" and question.answered_revision == 2


def test_patch_supersedes_only_after_all_question_fields_have_new_answers(client, s3_trip, db_session):
    question = ask(db_session, s3_trip, ["party", "transport_modes"])
    patch(client, s3_trip, [change("party", {"size": 2})])
    assert list_cards(client, s3_trip)[0]["status"] == "open"
    patch(client, s3_trip, [change("pace", "relaxed")])
    assert list_cards(client, s3_trip)[0]["status"] == "open"
    patch(client, s3_trip, [change("transport_modes", ["transit"])])
    assert list_cards(client, s3_trip) == []
    db_session.refresh(question)
    assert question.status == "superseded" and question.superseded_by_revision == 3
    assert answer(client, question, [], 3, status=409) == {"detail": "question_not_open", "status": "superseded"}


def test_answering_one_card_supersedes_other_fully_resolved_cards(client, s3_trip, db_session):
    old = ask(db_session, s3_trip, ["budget"])
    new = ask(db_session, s3_trip, ["budget", "party"])
    answer(client, new, [{"field": "party", "state": "value", "value": {"size": 2}},
                         {"field": "budget", "state": "value", "value": BUDGET}], 0)
    db_session.refresh(old)
    db_session.refresh(new)
    assert old.status == "superseded" and new.status == "answered"


def test_invalid_answers_and_revision_conflicts_do_not_close_questions(client, s3_trip, db_session):
    question = ask(db_session, s3_trip, ["party"])
    result = answer(client, question, [{"field": "party", "state": "value", "value": {"size": 0}}], 0, status=422)
    assert result["detail"] == "no_valid_changes"
    result = answer(client, question, [{"field": "party", "state": "value", "value": {"size": 2},
                                       "provenance": {"channel": "text"}}], 0, status=422)
    assert result["rejected"][0]["reason"] == "invalid_provenance"
    patch(client, s3_trip, [change("pace", "more")])
    assert answer(client, question, [], 0, status=409) == {"detail": "revision_conflict", "current_revision": 1}
    assert list_cards(client, s3_trip)[0]["status"] == "open"


@pytest.mark.parametrize("state", ["cancelled", "answered", "superseded"])
def test_all_closed_question_states_are_rejected(client, s3_trip, db_session, state):
    question = ask(db_session, s3_trip, ["party"])
    question.status = state
    if state == "answered":
        question.answered_revision = 0
    if state == "superseded":
        question.superseded_by_revision = 1
    db_session.flush()
    assert answer(client, question, [], 0, status=409) == {"detail": "question_not_open", "status": state}


def test_question_ownership_and_unknown_questions_have_identical_404(client, s3_trip, db_session):
    question = ask(db_session, s3_trip, ["party"])
    assert answer(client, question, [], 0, status=404, headers={"X-BL-Owner": "other"}) == {"detail": "question_not_found"}
    response = client.post(f"/api/v2/questions/{uuid4()}/answers", headers=OWNER, json={"expected_revision": 0, "answers": []})
    assert response.status_code == 404 and response.json() == {"detail": "question_not_found"}
