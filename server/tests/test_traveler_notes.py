import json
from uuid import UUID, uuid4

import pytest

from bianliang.workflow.models import AgentTurn, Message
from tests.assistant_helpers import req, send
from tests.test_workspace import BASE, OWNER, create_trip


def path(trip):
    return f"{BASE}/{trip}/traveler-notes"


def get_notes(client, trip):
    response = client.get(path(trip), headers=OWNER)
    assert response.status_code == 200
    return response.json()


def add_manual(client, trip, text, status=201):
    response = client.post(path(trip), json={"text": text}, headers=OWNER)
    assert response.status_code == status
    return response.json()


def note(text, quote=None):
    return {"text": text, "quote": text if quote is None else quote}


def context(model):
    return json.loads(model.calls[0]["messages"][1]["content"])


def check_audit(db_session, response, *private_fragments):
    turn = db_session.get(AgentTurn, UUID(response["turn_id"]))
    audit = json.dumps([turn.context_digest, turn.result, turn.applied, turn.model_calls], ensure_ascii=False)
    assert not any(fragment in audit for fragment in private_fragments)
    assert "traveler_notes" not in turn.context_digest


def test_voice_note_is_trip_scoped_outside_history_and_audit(client, db_session):
    quote = "女儿想穿汉服拍照"
    label = "女儿希望穿汉服留影"
    text = f"{quote}，我们两个人，怎么安排拍照？"
    event = uuid4().hex
    answer = {"text": f"{label}，可以给换装留出时间。", "basis": "none"}
    response, _ = send(client, {"intents": [{"kind": "question"}], "answer": answer,
        "traveler_notes": [note(label, "女儿想穿汉服 拍照")],
        "requirement_changes": [req("party", {"size": 2}, "两个人")]}, text=text, event=event, channel="voice")
    trip = response["trip_id"]
    stored, = get_notes(client, trip)
    assert stored["source"] == "chat" and stored["source_message_id"] == response["message_id"]
    assert stored["text"] == label and stored["quote"] == "女儿想穿汉服 拍照"
    assert db_session.get(Message, UUID(stored["source_message_id"])).channel == "voice"
    added, = [line for line in response["outcome_lines"] if line["kind"] == "traveler_note_added"]
    assert added == {"kind": "traveler_note_added", "note_id": stored["note_id"], "note_text": label, "text": f"已记下：{label}"}
    assert any(row.get("field") == "party" for row in response["applied"])
    assert response["visible_answer"] == answer["text"]
    check_audit(db_session, response, quote, stored["quote"], label)
    replay, model = send(client, text=text, event=event, channel="voice")
    assert replay == response and model.calls == []
    history = client.get(f"/api/v2/assistant/conversations/{response['conversation_id']}", headers=OWNER).json()
    assert history["messages"][-1]["outcome_lines"] == response["outcome_lines"]
    assert history["messages"][-1]["visible_answer"] == answer["text"]

    related, model = send(client, {"intents": [{"kind": "question"}], "answer": answer}, trip=trip, text="半天怎么安排？")
    assert related["conversation_id"] != response["conversation_id"] and related["versions"] == response["versions"]
    assert context(model)["recent_messages"] == []
    assert context(model)["traveler_notes"] == [{"note_id": stored["note_id"], "text": label}]
    check_audit(db_session, related, quote, label)
    _, model = send(client, {}, trip=create_trip(client)["trip_id"])
    assert context(model)["traveler_notes"] == []


@pytest.mark.parametrize(("entry", "message", "reason"), [
    (note("身体情况", "说过的旧话"), "不坐电梯；要避开吵闹", "quote_not_in_message"),
    (note("长" * 41, "不坐电梯"), "不坐电梯；要避开吵闹", "invalid_traveler_note_text"),
    (note("  \n", "不坐电梯"), "不坐电梯；要避开吵闹", "invalid_traveler_note_text"),
    (note("行动不便", "走" * 121), "走" * 121 + "；要避开吵闹", "traveler_note_quote_too_long"),
    ({"text": 1, "quote": "不坐电梯"}, "不坐电梯；要避开吵闹", "malformed_item"),
])
def test_invalid_addition_only_rejects_its_row(client, entry, message, reason):
    response, model = send(client, {"intents": [{"kind": "smalltalk"}], "answer": {"text": "先留出休息时间。", "basis": "none"},
        "traveler_notes": [entry, note("喜欢安静", "避开吵闹")]}, text=message)
    assert len(model.calls) == 1
    assert response["rejected"][0]["reason"] == reason and response["rejected"][0]["index"] == 0
    assert response["visible_answer"] == "先留出休息时间。"
    assert [row["text"] for row in get_notes(client, response["trip_id"])] == ["喜欢安静"]


@pytest.mark.parametrize("entries", [None, {"text": "不安静"}, [note("不安静", "原话不在这条")]])
def test_invalid_only_turn_does_not_create_trip(client, entries):
    response, model = send(client, {"traveler_notes": entries}, text="你好")
    assert len(model.calls) == 1 and response["trip_id"] is None
    if entries is None:
        assert response["rejected"] == []
    else:
        assert [row["reason"] for row in response["rejected"]] == [
            "malformed_list" if isinstance(entries, dict) else "quote_not_in_message"]


def test_duplicate_and_turn_limit_do_not_block_other_additions(client):
    first, _ = send(client, {"traveler_notes": [note("喜欢拍照", "想拍照")]}, text="想拍照")
    trip = first["trip_id"]
    add_manual(client, trip, "Ａ组同行")
    entries = [note("A 组同行", "四人同行"), note("想留影", "想拍照"), note("怕吵"), note("下午接人"), note("纪念日"), note("喜欢花")]
    response, _ = send(client, {"traveler_notes": entries}, trip=trip, text="四人同行，想拍照，怕吵，下午接人，纪念日，喜欢花")
    assert [(row["index"], row["reason"]) for row in response["rejected"]] == [
        (0, "traveler_note_duplicate"), (1, "traveler_note_duplicate"), (5, "traveler_note_turn_limit")]
    assert [row["text"] for row in get_notes(client, trip)] == ["喜欢拍照", "Ａ组同行", "怕吵", "下午接人", "纪念日"]
    assert len([row for row in response["outcome_lines"] if row.get("reason") == "traveler_note_duplicate"]) == 1


def test_existing_note_outlives_recent_messages_but_history_is_not_quote_evidence(client, db_session):
    first, _ = send(client, {"traveler_notes": [note("想拍照")]}, text="想拍照")
    conversation = UUID(first["conversation_id"])
    trip = first["trip_id"]
    response, _ = send(client, {"traveler_notes": [note("想留影", "想拍照")]}, trip=trip, conversation=conversation, text="嗨")
    assert response["rejected"] == [{"kind": "traveler_notes", "index": 0, "reason": "quote_not_in_message"}]
    db_session.add_all(Message(conversation_id=conversation, role="user", channel="text", content=f"新消息{index}")
                       for index in range(18))
    db_session.commit()
    _, model = send(client, {}, trip=trip, conversation=conversation)
    prompt = context(model)
    assert len(prompt["recent_messages"]) == 16
    assert all("想拍照" not in row["content"] for row in prompt["recent_messages"])
    assert prompt["traveler_notes"][0]["text"] == "想拍照"


def test_correction_at_capacity_removals_cannot_cross_trip_or_use_old_quote(client, db_session):
    trip = create_trip(client)["trip_id"]
    other = create_trip(client)["trip_id"]
    foreign = add_manual(client, other, "另一趟的备注")
    original = add_manual(client, trip, "推婴儿车")
    for index in range(19):
        add_manual(client, trip, f"同行说明 {index}")
    assert add_manual(client, trip, "满了", 409) == {"detail": "traveler_note_limit"}
    message = "不推婴儿车了，带背带，也想买花"
    removals = [{"note_id": identity, "quote": quote} for identity, quote in (
        (foreign["note_id"], "不推婴儿车了"), (str(uuid4()), "不推婴儿车了"),
        (original["note_id"], "上次说带车"), (original["note_id"], "不推婴儿车了"))]
    response, _ = send(client, {"traveler_notes": [note("带背带"), note("想买花")], "traveler_note_removals": removals,
                               "requirement_changes": [req("party", {"size": 2}, "两个人")]},
                       text=message + "，我们两个人", trip=trip)
    assert [row["reason"] for row in response["rejected"]] == [
        "traveler_note_not_found", "traveler_note_not_found", "quote_not_in_message", "traveler_note_limit"]
    assert {row["kind"] for row in response["applied"]} >= {"traveler_note_added", "traveler_note_removed", "requirement"}
    removed, = [line for line in response["outcome_lines"] if line["kind"] == "traveler_note_removed"]
    assert removed == {"kind": "traveler_note_removed", "text": "已不再记：推婴儿车", "note_id": original["note_id"], "note_text": "推婴儿车"}
    assert len(get_notes(client, trip)) == 20 and get_notes(client, trip)[-1]["text"] == "带背带"
    assert get_notes(client, other) == [foreign]
    check_audit(db_session, response, "推婴儿车", "带背带")
    _, model = send(client, {}, trip=trip, conversation=response["conversation_id"])
    assert original["note_id"] not in {row["note_id"] for row in context(model)["traveler_notes"]}


def test_manual_crud_requires_trip_ownership_and_valid_text(client):
    trip = create_trip(client)["trip_id"]
    other = create_trip(client)["trip_id"]
    assert get_notes(client, trip) == []
    for text in (" ", "长" * 41, "测试\x00", 4):
        add_manual(client, trip, text, 422)
    stored = add_manual(client, trip, "  陪家人过纪念日  ")
    assert stored["text"] == "陪家人过纪念日" and stored["trip_id"] == trip
    assert stored["source"] == "manual" and stored["quote"] is stored["source_message_id"] is None
    assert add_manual(client, trip, "陪家人过 纪念日", 409) == {"detail": "traveler_note_duplicate"}
    stranger = {"X-BL-Owner": "stranger"}
    current = f"{path(trip)}/{stored['note_id']}"
    assert client.get(path(trip), headers=stranger).status_code == 404
    assert client.post(path(trip), json={"text": "越权"}, headers=stranger).status_code == 404
    assert client.delete(current, headers=stranger).status_code == 404
    assert client.delete(f"{path(other)}/{stored['note_id']}", headers=OWNER).json() == {"detail": "traveler_note_not_found"}
    assert client.delete(current, headers=OWNER).status_code == 204
    assert client.delete(current, headers=OWNER).status_code == 404
    assert get_notes(client, trip) == []


def test_manual_writes_use_origin_and_csrf(client, monkeypatch):
    monkeypatch.setenv("BL_TEST_OWNER_HEADER", "0")
    monkeypatch.setenv("BL_PUBLIC_BASE_URL", "http://testserver")
    valid = {"X-BL-CSRF": "1", "Origin": "http://testserver"}
    trip = client.post(BASE, headers=valid, json={"city": "kaifeng"}).json()["trip_id"]
    stored = client.post(path(trip), headers=valid, json={"text": "想拍照"}).json()
    for headers in ({}, valid | {"Origin": "https://incorrect.invalid"}):
        assert client.post(path(trip), headers=headers, json={"text": "想看演出"}).json() == {"detail": "csrf_failed"}
        assert client.delete(f"{path(trip)}/{stored['note_id']}", headers=headers).status_code == 403
    assert client.get(path(trip)).json() == [stored]


def test_model_side_note_slips_are_dropped_without_a_visible_line():
    from bianliang.workflow.outcomes import NOTE_REJECTION_TEXT, SILENT_NOTE_ISSUES
    # 原话对不上 / 文字超长是小汴梁自己写错，游客无从处理；只有游客能处理的原因才显示。
    assert {"quote_not_in_message", "invalid_traveler_note_text", "traveler_note_quote_too_long"} == SILENT_NOTE_ISSUES
    assert "traveler_note_limit" not in SILENT_NOTE_ISSUES and "traveler_note_limit" in NOTE_REJECTION_TEXT


def test_crowd_preferences_with_nothing_to_avoid_is_saved_as_unlimited():
    from bianliang.assistant.contract import RequirementChange
    change = RequirementChange(field="crowd_preferences", state="value", strength="soft",
                               value={"avoid_crowds": False, "avoid_queues": False}, quote="设成不限")
    assert (change.state, change.value, change.strength) == ("unlimited", None, None)
    kept = RequirementChange(field="crowd_preferences", state="value", strength="soft",
                             value={"avoid_crowds": True, "avoid_queues": False}, quote="避开人多")
    assert kept.state == "value"


def test_removed_notes_reach_the_next_turn_only_as_void_items_and_stay_out_of_audit(client, db_session):
    label, other = "女儿希望穿汉服留影", "同行有老人"
    first, _ = send(client, {"traveler_notes": [note(label, "女儿想穿汉服拍照"), note(other, "同行有老人")]},
                    text="女儿想穿汉服拍照，同行有老人")
    trip, conversation = first["trip_id"], first["conversation_id"]
    notes = {row["text"]: row["note_id"] for row in get_notes(client, trip)}
    _, model = send(client, {}, trip=trip, conversation=conversation, text="上午怎么安排？")
    assert "removed_traveler_notes" not in context(model)

    # 聊天里说“忘掉”：下一轮上下文带上作废条目，仍有效的不在其中。
    forget, _ = send(client, {"traveler_note_removals": [{"note_id": notes[label], "quote": "汉服的事忘掉吧"}]},
                     trip=trip, conversation=conversation, text="汉服的事忘掉吧")
    response, model = send(client, {}, trip=trip, conversation=conversation, text="上午怎么安排？")
    prompt = context(model)
    assert prompt["removed_traveler_notes"] == [label]
    assert [row["text"] for row in prompt["traveler_notes"]] == [other]
    turn = db_session.get(AgentTurn, UUID(response["turn_id"]))
    assert "removed_traveler_notes" not in turn.context_digest
    assert label not in json.dumps(turn.context_digest, ensure_ascii=False)

    # 在页面上删掉的（聊天里只有“已记下”回执）也算作废。
    assert client.delete(f"{path(trip)}/{notes[other]}", headers=OWNER).status_code in (200, 204)
    _, model = send(client, {}, trip=trip, conversation=conversation, text="下午呢？")
    assert sorted(context(model)["removed_traveler_notes"]) == sorted([label, other])


def test_removed_notes_fall_out_with_the_recent_message_window(client, db_session):
    label = "同行爱人恐高"
    first, _ = send(client, {"traveler_notes": [note(label, "爱人恐高")]}, text="爱人恐高")
    trip, conversation = first["trip_id"], UUID(first["conversation_id"])
    note_id = get_notes(client, trip)[0]["note_id"]
    send(client, {"traveler_note_removals": [{"note_id": note_id, "quote": "恐高那条删了"}]},
         trip=trip, conversation=conversation, text="恐高那条删了")
    db_session.add_all(Message(conversation_id=conversation, role="user", channel="text", content=f"新消息{index}")
                       for index in range(18))
    db_session.commit()
    _, model = send(client, {}, trip=trip, conversation=conversation)
    assert "removed_traveler_notes" not in context(model)
