from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, ValidationError, model_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import select

from bianliang.calendar_types import CalendarDate, ClockTime, EndTime
from bianliang.content.models import CatalogItem
from bianliang.itinerary.models import ItineraryVersion
from bianliang.jobs import schemas as job_schemas, service as jobs
from bianliang.jobs.errors import JobError
from bianliang.jobs.models import PlanningJob
from bianliang.planning import input_adjustments
from bianliang.planning.models import CandidatePlan
from bianliang.planning.prepare import value
from bianliang.requirements import service as requirements
from bianliang.requirements.errors import RequirementError
from bianliang.requirements.fields import VisitMinutes
from bianliang.requirements.schemas import PatchResult
from bianliang.time_words import PERIOD_WINDOWS
from bianliang.workflow.interests import apply_interest_changes
from bianliang.workflow.replanning import local_time
from bianliang.workspace import service as workspace
from bianliang.workspace.errors import WorkspaceError
from bianliang.workspace.models import BasketItem, InterestSnapshot
from bianliang.workspace.schemas import RequestBody, Revision


STOP_FIELDS = {"move_day": "day_assignments", "duration": "visit_durations"}
PERIOD_LABELS = {"morning": "上午", "afternoon": "下午", "evening": "晚上"}


class StopAdjustment(RequestBody):
    op: Literal["remove", "move_day", "duration", "period", "free_time"]
    item_id: str = Field(min_length=1)
    date: CalendarDate | None = None
    minutes: VisitMinutes | None = None
    period: Literal["morning", "afternoon", "evening"] | None = None
    # free_time：把空闲时段推荐的地方加进那天的这段空闲（希望在这段时间里开始），不在素材篮里的也可以。
    start: ClockTime | None = None
    end: EndTime | None = None
    # 同一站还算作的其他篮子项（在篮子里的店吃篮子里的菜，总纲第 6 节）：删掉、挪天时一起处理。
    with_item_ids: list[str] = Field(default_factory=list, max_length=10)
    expected_revision: Revision

    @model_validator(mode="wrap")
    @classmethod
    def valid_parameters(cls, value, handler):
        try:
            body = handler(value)
        except ValidationError as error:
            messages = {"op": "未知的调整操作", "period": "请选择上午、下午或晚上", "date": "请填写有效的年月日",
                        "minutes": "停留时长须为 10 到 600 之间的整数分钟", "item_id": "请选择素材篮中的目标",
                        "start": "请填写有效的开始时间", "end": "请填写有效的结束时间",
                        "with_item_ids": "请选择素材篮中的目标",
                        "expected_revision": "请提供当前版本号"}
            location = error.errors()[0]["loc"]
            message = messages.get(location[0] if location else None, "调整请求含不支持的参数")
            raise PydanticCustomError("invalid_stop_adjustment", message) from error
        if body.with_item_ids and body.op not in ("remove", "move_day"):
            raise PydanticCustomError("invalid_stop_adjustment", "调整操作与所填参数不匹配")
        provided = body.model_fields_set - {"op", "item_id", "expected_revision", "with_item_ids"}
        required = {"remove": set(), "move_day": {"date"}, "duration": {"minutes"}, "period": {"period"},
                    "free_time": {"date", "start", "end"}}[body.op]
        allowed = required | ({"date"} if body.op == "period" else set())
        if not required <= provided <= allowed or any(getattr(body, key) is None for key in provided):
            raise PydanticCustomError("invalid_stop_adjustment", "调整操作与所填参数不匹配")
        if body.op == "free_time" and body.start >= body.end:
            raise PydanticCustomError("invalid_stop_adjustment", "空闲时段的开始时间须早于结束时间")
        return body


class StopAdjustmentResult(RequestBody):
    applied: str
    job_id: UUID | None


def has_initial_candidate(session, trip):
    if trip.current_itinerary_version_id is not None:
        return False
    candidate = select(CandidatePlan.candidate_id).join(PlanningJob).where(
        CandidatePlan.trip_id == trip.trip_id, PlanningJob.kind == "initial", PlanningJob.status == "succeeded")
    return session.scalar(candidate.limit(1)) is not None


def create_initial_job(session, trip, owner, turn_id, *, refresh_candidate):
    with session.begin_nested():
        if refresh_candidate:
            snapshot = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
            if workspace.needs_interest_confirmation(trip, snapshot):
                workspace.confirm_interests(session, trip.trip_id, owner, trip.basket_revision)
        return jobs.create_job(session, trip.trip_id, owner, job_schemas.CreateJob(kind="initial", idempotency_key=str(turn_id)))


def same_stop_items(session, trip, item_id):
    """当前行程和最新方案里，以 item_id 为主项的一站还同时算作哪些篮子项。"""
    days = []
    if trip.current_itinerary_version_id:
        days.extend(session.get(ItineraryVersion, trip.current_itinerary_version_id).content.get("days", []))
    latest = session.scalar(select(CandidatePlan).where(CandidatePlan.trip_id == trip.trip_id)
                            .order_by(CandidatePlan.created_at.desc()).limit(1))
    if latest is not None:
        days.extend(latest.days or [])
    return {item for day in days for row in day.get("activities", []) if row.get("item_id") == item_id
            for item in row.get("satisfies_items") or [] if item != item_id}


def other_unconfirmed_changes(session, trip, targets):
    """素材篮里是否还有没确认的改动（删站时不算要删的项）：单点调整不能把素材篮里没确认的改动一起生效。"""
    snapshot = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
    if not workspace.needs_interest_confirmation(trip, snapshot):
        return False
    confirmed = {entry["item_id"]: (entry["priority"], entry["rank"], entry["expression"])
                 for entry in (snapshot.entries if snapshot else []) if entry["item_id"] not in targets}
    active = {row.item_id: (row.priority, row.rank, row.expression) for row in session.scalars(select(BasketItem).where(
        BasketItem.trip_id == trip.trip_id, BasketItem.removed_at.is_(None))) if row.item_id not in targets}
    return active != confirmed


def stop_values(document, name, updates):
    return {**(document[name]["value"] or {}), **updates}


def remove_stop_values(document, changes, removals, channel):
    updated = {change["field"]: change for change in changes}
    for name in STOP_FIELDS.values():
        condition = updated.get(name, document[name])
        if condition["state"] != "value":
            continue
        values = condition["value"]
        removed_keys = values.keys() & removals.keys()
        if removed_keys:
            quote = "、".join(dict.fromkeys(removals[key] for key in sorted(removed_keys)))
            updated[name] = {"field": name, "state": "value", "value": {key: val for key, val in values.items() if key not in removed_keys},
                             "provenance": {"channel": channel, "quote": quote}}
    return list(updated.values())


@dataclass
class WrittenInputs:
    patch: PatchResult | None = None
    snapshot: InterestSnapshot | None = None
    requirements_before: dict | None = None
    interests_before: InterestSnapshot | None = None
    adjustment: dict | None = None
    rejected: list = field(default_factory=list)


def save_plan_inputs(session, trip, owner, changes, interests, *, channel, defer=False, now=None, pending=None,
                     stop_edit=False):
    saved = WrittenInputs()
    if not (changes or interests or pending):
        return saved
    document = requirements.current_document(session, trip)
    previous = session.get(InterestSnapshot, trip.current_interest_snapshot_id) if trip.current_interest_snapshot_id else None
    stop_edit = stop_edit or any(change["field"] in STOP_FIELDS.values() and change["state"] == "value" for change in changes) or any(
        payload.get("from") and (payload["change"]["action"] == "remove" or payload["change"].get("timing"))
        for payload in interests)
    writes = changes
    last_edits = {payload["change"]["item_id"]: payload["change"] for payload in interests}
    removals = {key: edit["quote"] for key, edit in last_edits.items() if edit["action"] == "remove"}
    if removals and (channel == "card" or trip.current_itinerary_version_id or has_initial_candidate(session, trip)):
        writes = remove_stop_values(document, changes, removals, channel)
    if writes or pending:
        revision = trip.requirement_revision
        try:
            saved.patch = requirements.apply_changes(session, trip, revision, writes, defer_adjustment=True,
                                                     arrange_card=channel == "card", now=now,
                                                     defer_free_periods=pending or None)
            saved.rejected = saved.patch.rejected
            if changes and saved.patch.revision != revision:
                saved.requirements_before = document
        except RequirementError as error:
            saved.rejected = error.body.get("rejected", [{"reason": error.body["detail"]}])
    if interests:
        saved.snapshot, _ = apply_interest_changes(session, trip, owner, interests, channel=channel, defer_adjustment=True)
        saved.interests_before = previous
    if stop_edit and (saved.patch or saved.snapshot) and trip.current_itinerary_version_id:
        if workspace.needs_interest_confirmation(trip, saved.snapshot or previous):
            workspace.confirm_interests(session, trip.trip_id, owner, trip.basket_revision, formal_adjustment=True)
            saved.interests_before = previous
    if not defer and (saved.requirements_before is not None or saved.interests_before is not None):
        saved.adjustment = input_adjustments.queue_adjustment(session, trip, requirements_before=saved.requirements_before,
                                                               interests_before=saved.interests_before, now=now)
    return saved


def apply_stop_adjustment(session, trip_id, owner, body):
    trip = workspace.get_trip(session, trip_id, owner, lock=True)
    revision = trip.requirement_revision if body.op in STOP_FIELDS else trip.basket_revision
    if body.expected_revision != revision:
        raise WorkspaceError(409, "revision_conflict", current_revision=revision)
    entry = workspace.active_item(session, trip_id, body.item_id)
    if entry is None and body.op != "free_time":
        raise WorkspaceError(422, "只能调整素材篮里的景点、演出或美食")
    wanted = [item_id for item_id in dict.fromkeys(body.with_item_ids) if item_id != body.item_id]
    if wanted and not set(wanted) <= same_stop_items(session, trip, body.item_id):
        raise WorkspaceError(422, "这一站不包含所选的其他项目，请刷新后再试")
    companions = [row for item_id in wanted if (row := workspace.active_item(session, trip_id, item_id)) is not None]
    if trip.lifecycle == "finished":
        raise WorkspaceError(409, "旅行已结束")
    if other_unconfirmed_changes(session, trip, {body.item_id, *wanted} if body.op == "remove" else set()):
        raise WorkspaceError(409, "basket_unconfirmed")
    document = requirements.current_document(session, trip)
    if body.date and requirements.outside_dates([body.date], requirements.dates_value(document)):
        raise WorkspaceError(422, "所选日期不在行程内")
    if body.op == "free_time":
        if str(body.date) in (value(document, "free_days") or []):
            raise WorkspaceError(422, "这天设成了自由活动，请先在出行条件里取消，再加入")
        now = local_time()
        if (body.date, body.end) <= (now.date(), now.strftime("%H:%M")):
            raise WorkspaceError(422, "这段空闲已经过去了")
    catalog = session.get(CatalogItem, body.item_id)
    if entry is None and (catalog is None or catalog.publish_status != "published"):
        raise WorkspaceError(422, "这项目标已下架，请换一个")
    if body.op != "remove" and catalog.publish_status != "published":
        raise WorkspaceError(422, "这项目标已下架，只能从素材篮移除")
    title = "、".join([catalog.title, *(session.get(CatalogItem, row.item_id).title for row in companions)])
    day = f"{body.date.month}月{body.date.day}日" if body.date else ""
    changes, interests = [], []
    if body.op in STOP_FIELDS:
        name = STOP_FIELDS[body.op]
        update = str(body.date) if body.op == "move_day" else {"minutes": body.minutes}
        text = f"已把{title}挪到{day}" if body.op == "move_day" else f"已把{title}的停留时长改为{body.minutes}分钟"
        targets = [body.item_id, *(row.item_id for row in companions)] if body.op == "move_day" else [body.item_id]
        changes.append({"field": name, "state": "value", "value": stop_values(document, name, dict.fromkeys(targets, update)),
                        "provenance": {"channel": "card"}})
    elif body.op == "free_time":
        window = f"{body.start}–{body.end}"
        timing = {"date": str(body.date), "date_label": day, "start": body.start, "end": body.end, "time_label": window}
        change = {"item_id": body.item_id, "action": "add", "priority": entry.priority if entry else "want",
                  "rank": entry.rank if entry else None, "quote": f"加进{day}{window}的空闲", "timing": timing,
                  "timing_quote": f"{day}{window}"}
        interests.append({"from": {"expression": entry.expression} if entry else None, "change": change})
        text = f"已加入{title}，尽量排在{day} {window}"
    else:
        change = {"item_id": body.item_id, "action": "remove", "priority": entry.priority, "rank": entry.rank,
                  "quote": "删掉这一站"}
        text = f"已从素材篮移除{title}"
        if body.op == "period":
            label = PERIOD_LABELS[body.period]
            start, end = PERIOD_WINDOWS[label]
            timing = {"start": start, "end": end, "time_label": label}
            if body.date:
                timing.update(date=str(body.date), date_label=day)
            change.update(action="add", timing=timing, quote=f"改到{day}{label}", timing_quote=f"{day}{label}")
            text = f"已把{title}的时段偏好改为{day}{label}"
        interests.append({"from": {"expression": entry.expression}, "change": change})
        if body.op == "remove":
            interests.extend({"from": {"expression": row.expression},
                              "change": {**change, "item_id": row.item_id, "priority": row.priority, "rank": row.rank}}
                             for row in companions)
    saved = save_plan_inputs(session, trip, owner, changes, interests, channel="card", stop_edit=body.op == "free_time")
    if saved.rejected:
        raise WorkspaceError(422, "当前行程条件不支持这项调整")
    if trip.current_itinerary_version_id:
        adjustment = saved.adjustment or {}
        if adjustment.get("detail"):
            return {"applied": text + "。当前行程条件无法生成调整方案。", "job_id": None}
        return {"applied": text + "。" + adjustment.get("text", "没有需要重排的剩余日期。"), "job_id": adjustment.get("job_id")}
    try:
        job, _ = create_initial_job(session, trip, owner, uuid4(), refresh_candidate=True)
    except JobError as error:
        if error.body["detail"] != "planning_prerequisites_failed":
            raise
        reasons = {row["code"] for row in error.body.get("reasons", [])}
        missing = "请先选择想去或想吃的目标" if reasons == {"interests_not_confirmed"} else "请补齐规划所需的条件"
        return {"applied": text + "。" + missing + "。", "job_id": None}
    except WorkspaceError as error:
        if error.detail != "no_participating_interests":
            raise
        return {"applied": text + "。请先选择想去或想吃的目标。", "job_id": None}
    return {"applied": text + "，正在重新安排。", "job_id": str(job.job_id)}
