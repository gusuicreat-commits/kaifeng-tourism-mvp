"""Opt-in real model checks in a disposable local database; never load .env."""
import argparse
import asyncio
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import traceback
from uuid import UUID, uuid4

import psycopg
from fastapi.encoders import jsonable_encoder
from psycopg import sql
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.sql.ddl import sort_tables
import yaml

from bianliang.assistant.client import OpenAICompatibleClient
from bianliang.config import Settings
from bianliang.content import models as content
from bianliang.content.repo import list_catalog
from bianliang.db import Base
from bianliang.itinerary.confirmation import confirm
from bianliang.itinerary.schemas import ConfirmItinerary
from bianliang.jobs.schemas import CreateJob
from bianliang.jobs.models import PlanningJob
from bianliang.jobs.service import create_job
from bianliang.jobs.worker import Worker
from bianliang.providers.security import redactor
from bianliang.requirements import service as requirements
from bianliang.workspace import schemas, service as workspace
from bianliang.workspace.traveler_notes import ADD_KIND, REMOVE_KIND, notes_for
from bianliang.workspace.lodging import put_overnight
from bianliang.workspace.lodging_schemas import OvernightWrite
from bianliang.workflow.models import Conversation, Message, WorkflowRun
from bianliang.workflow.schemas import SendMessage
from bianliang.workflow.service import send_message
from bianliang.workflow.state import local_today, read_state

OWNER = "assistant-live-check"
ROOT = Path(__file__).resolve().parents[3]


class PresetCandidateError(ValueError):
    def __init__(self, diagnostics):
        super().__init__("preset_candidate_not_confirmable")
        self.diagnostics = diagnostics


@contextmanager
def temporary_database():
    name = "bianliang_assistant_check_" + secrets.token_hex(6)
    with psycopg.connect("postgresql://bianliang@127.0.0.1:5433/postgres", autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        engine = None
        try:
            url = f"postgresql+psycopg://bianliang@127.0.0.1:5433/{name}"
            env = {**os.environ, "BL_DATABASE_URL": url, "PYTHONDONTWRITEBYTECODE": "1"}
            subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT / "server", env=env,
                           check=True, capture_output=True)
            engine = create_engine(url)
            yield engine
        finally:
            if engine is not None:
                engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def copy_public_catalog(source_url, target):
    source = create_engine(source_url)
    if source.url.host != "127.0.0.1" or source.url.port != 5433:
        source.dispose()
        raise ValueError("local_catalog_required")
    tables = {value.__table__ for value in vars(content).values() if isinstance(value, type)
              and value is not Base and hasattr(value, "__tablename__")}
    # Content revisions point at maintenance change sets; copy referenced tables so foreign keys hold.
    while extra := {fk.column.table for table in tables for fk in table.foreign_keys} - tables:
        tables |= extra
    try:
        with source.connect() as reader, target.begin() as writer:
            reader.exec_driver_sql("SET TRANSACTION READ ONLY")
            for table in sort_tables(tables):
                rows = [dict(row) for row in reader.execute(select(table)).mappings()]
                for batch in self_reference_batches(table, rows):
                    writer.execute(table.insert(), batch)
    finally:
        source.dispose()


def self_reference_batches(table, rows):
    """Order rows of a self-referencing table so referenced rows are inserted first."""
    links = [(fk.parent.name, fk.column.name) for fk in table.foreign_keys if fk.column.table is table]
    if not links:
        return [rows] if rows else []
    known = {row[column] for row in rows for _, column in links}
    inserted, pending, batches = set(), rows, []
    while pending:
        ready = [row for row in pending
                 if all(row[child] is None or row[child] not in known or row[child] in inserted for child, _ in links)]
        if not ready:
            raise ValueError(f"{table.name}_self_reference_cycle")
        batches.append(ready)
        inserted |= {row[column] for row in ready for _, column in links}
        pending = [row for row in pending if not any(row is done for done in ready)]
    return batches


def selected_item(session, spec):
    if spec.get("item_id"):
        item = session.get(content.CatalogItem, spec["item_id"])
        if item is None or item.publish_status != "published":
            raise ValueError("preset_catalog_item_missing")
        return item.item_id
    rows = list_catalog(session, spec.get("type"), spec["query"], 1, 0)["items"]
    if not rows:
        raise ValueError("preset_catalog_item_missing")
    return rows[0]["item_id"]


def prepare_case(session, case):
    preset = case.get("preset")
    if preset is None:
        return None
    trip = workspace.create_trip(session, OWNER, "kaifeng")
    for spec in preset.get("interests", []):
        workspace.put_item(session, trip.trip_id, OWNER, selected_item(session, spec), schemas.BasketItemWrite(
            expected_revision=trip.basket_revision, priority=spec.get("priority", "want"), note=spec.get("note")))
    if preset.get("confirm_interests"):
        workspace.confirm_interests(session, trip.trip_id, OWNER, trip.basket_revision)
    for spec in preset.get("unconfirmed_interests", []):
        workspace.put_item(session, trip.trip_id, OWNER, selected_item(session, spec), schemas.BasketItemWrite(
            expected_revision=trip.basket_revision, priority=spec.get("priority", "want")))
    changes = [{**raw, "provenance": {"channel": "text", "quote": "联调预置条件"}} for raw in preset.get("requirements", [])]
    if changes:
        patched = requirements.apply_changes(session, trip, trip.requirement_revision, changes)
        if patched.rejected:
            raise ValueError("preset_requirements_rejected")
    for night, place in preset.get("overnights", {}).items():
        put_overnight(session, trip.trip_id, OWNER, date.fromisoformat(night), OvernightWrite(
            expected_lodging_revision=trip.lodging_revision, kind="custom_location", place=place,
            provenance={"channel": "card"}))
    for fields in preset.get("questions", []):
        requirements.ask_question(session, trip.trip_id, fields, {"title": "请补充条件"})
    if preset.get("job") and not (preset.get("candidate") or preset.get("itinerary")):
        create_job(session, trip.trip_id, OWNER, CreateJob(kind="initial", idempotency_key=uuid4().hex))
    return trip.trip_id


def prepare_history(session, trip_id, history):
    if history is None:
        return None
    conversation = Conversation(owner_ref=OWNER, trip_id=trip_id)
    session.add(conversation)
    session.flush()
    start = datetime.now(UTC) - timedelta(seconds=len(history))
    session.add_all(Message(conversation_id=conversation.conversation_id, role=row["role"], channel="text",
                            content=row["content"], created_at=start + timedelta(seconds=index))
                    for index, row in enumerate(history))
    return conversation.conversation_id


def resolve_case_dates(value, today):
    if isinstance(value, str):
        return re.sub(r"\{today\+([0-9]+)\}",
                      lambda match: (today + timedelta(days=int(match[1]))).isoformat(), value)
    if isinstance(value, list):
        return [resolve_case_dates(entry, today) for entry in value]
    if isinstance(value, dict):
        return {resolve_case_dates(key, today): resolve_case_dates(entry, today) for key, entry in value.items()}
    return value


def check_answer(response, expected, *, conditions=None):
    answer = response["display_text"]
    if response["stop_reason"] != "final" or not answer.strip():
        raise ValueError("answer_check_no_final_text")
    applied = response.get("applied", [])
    if "arrange_inputs" in expected:
        cards = [row["inputs"] for row in applied if row["kind"] == "arrange_card"]
        wanted = expected["arrange_inputs"]
        if wanted is None:
            if cards:
                raise ValueError("answer_check_unexpected_arrange_card")
        elif (len(cards) != 1 or (not wanted and cards[0])
              or any(cards[0].get(key) != value for key, value in wanted.items())):
            raise ValueError("answer_check_arrange_inputs_mismatch")
    blocked_fields = expected.get("no_direct_requirements", [])
    if any(row["kind"] == "requirement" and ("*" in blocked_fields or row.get("field") in blocked_fields)
           for row in applied):
        raise ValueError("answer_check_requirement_saved_directly")
    questions = response.get("questions", [])
    open_fields = {field for row in questions if row["status"] == "open" for field in row["fields"]}
    for field in expected.get("question_fields", []):
        if field not in open_fields:
            raise ValueError(f"answer_check_missing_question: {field}")
    if open_fields.intersection(expected.get("no_question_fields", [])):
        raise ValueError("answer_check_unexpected_question")
    for field, kind in (("traveler_notes_added", ADD_KIND), ("traveler_notes_removed", REMOVE_KIND)):
        if field in expected and sum(row["kind"] == kind for row in applied) != expected[field]:
            raise ValueError(f"answer_check_unexpected_effect_count: {kind}")
    if terms := expected.get("visible_mentions_any"):
        if not any(term in (response.get("visible_answer") or "") for term in terms):
            raise ValueError("answer_check_missing_visible_reference")
    saved_fields = {row["field"] for row in applied if row["kind"] == "requirement"}
    for field, values in expected.get("direct_requirements", {}).items():
        if field not in saved_fields:
            raise ValueError(f"answer_check_missing_direct_requirement: {field}")
        condition = (conditions or {}).get(field, {})
        if any(condition.get(key) != value for key, value in values.items()):
            raise ValueError(f"answer_check_requirement_value_mismatch: {field}")
    new_ids = {row["proposal_id"] for row in applied if row["kind"] == "proposal"}
    if expected.get("no_proposals") and new_ids:
        raise ValueError("answer_check_unexpected_proposal")
    if terms := expected.get("mentions_any"):
        fields = expected.get("or_history_proposal_for", [])
        question_fields = expected.get("or_question_for", [])
        enabled = {button.get("proposal_id") for button in response.get("confirmation_buttons", [])
                   if button["kind"] == "proposal" and button["enabled"]}
        mention_text = (response.get("visible_answer") or "") if fields or question_fields else answer
        proposed = any(row["proposal_id"] in new_ids & enabled and row["payload"].get("quote_turn") == "history"
                       and row["payload"]["object"] in fields
                       and any(term in row["payload"]["change"]["quote"] for term in terms)
                       for row in response.get("proposals", []))
        asked = any(row["status"] == "open" and set(question_fields).intersection(row["fields"])
                    and any(term in row["card"].get("walking_limit_quote", "") for term in terms)
                    for row in questions)
        if not any(term in mention_text for term in terms) and not proposed and not asked:
            raise ValueError("answer_check_missing_reference")
    if any(term in answer for term in expected.get("omits", [])):
        raise ValueError("answer_check_unrelated_reference")


def prepare_plan(sessions, trip_id, *, itinerary=False):
    with sessions.begin() as session:
        job, _ = create_job(session, trip_id, OWNER, CreateJob(kind="initial", idempotency_key=uuid4().hex))
    Worker(sessions, worker_id="assistant-preset").run_once(job_id=job.job_id)
    with sessions() as session:
        state = read_state(session, trip_id, OWNER)
        candidate = state["candidate"]
        job = state["job"] or {}
        diagnostics = {"review": (candidate or {}).get("review"), "business_result": job.get("business_result"),
                       "gaps": (job.get("result_ref") or {}).get("gaps", []), "job_status": job.get("status"),
                       "job_error": job.get("error"), "candidate_id": (candidate or {}).get("candidate_id")}
        if not candidate or not candidate["confirmable"]:
            raise PresetCandidateError(diagnostics)
        if itinerary:
            confirm(session, trip_id, OWNER, ConfirmItinerary(candidate_id=UUID(candidate["candidate_id"]),
                idempotency_key=uuid4().hex,
                expected_base_itinerary_version_id=state["versions"]["itinerary_version_id"],
                expected_progress_version=state["versions"]["progress_version"]))
        return diagnostics


def write_dump(directory, name, index, payload):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for key in ("TOURISM_LLM_API_KEY", "AMAP_WEB_SERVICE_KEY", "QWEATHER_API_KEY", "FLYAI_API_KEY", "DASHSCOPE_API_KEY"):
        redactor.register(os.environ.get(key, ""))
    slug = re.sub(r"[^\w.-]+", "_", name).strip(".")
    slug = slug.encode("utf-8")[:160].decode("utf-8", errors="ignore") or "case"
    digest = sha256(name.encode("utf-8")).hexdigest()[:8]
    path = directory / f"{slug}.{digest}.{index:02}.json"
    path.write_text(json.dumps(redactor.clean(jsonable_encoder(payload)), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def dump_turn(directory, name, index, response, diagnostics):
    payload = {"case_name": name, "round": index, "stage": response["stage"],
               "input_stage": diagnostics.get("stage"), "stop_reason": response["stop_reason"],
               **{key: diagnostics.get(key) for key in ("model_calls", "tool_calls", "raw_final_output", "agent_result")},
               "basket_note_reminders": diagnostics.get("basket_note_reminders", []),
               "preset": diagnostics.get("preset"),
               "checked_requirements": diagnostics.get("checked_requirements"),
               "traveler_note_count": diagnostics.get("traveler_note_count"),
               **{key: response.get(key) for key in ("applied", "rejected", "answer", "outcome_lines", "display_text",
                                                     "proposals", "questions", "confirmation_buttons")}}
    return write_dump(directory, name, index, payload)


def dump_failure(directory, name, error):
    frames = traceback.extract_tb(error.__traceback__)
    locations = [{"file": frame.filename, "line": frame.lineno, "function": frame.name} for frame in frames]
    return write_dump(directory, name, 0, {"case_name": name, "round": 0, "stage": "unavailable",
        "stop_reason": "preset_or_check_failed", "error": {"type": type(error).__name__, "message": str(error),
                                                            "locations": locations}, "preset": getattr(error, "diagnostics", None)})


class FinishJobClient:
    def __init__(self, client, sessions, trip_id):
        self.client, self.sessions, self.done = client, sessions, False
        self.model_name = client.model_name
        with sessions() as session:
            self.job_id = session.scalar(select(PlanningJob.job_id).where(PlanningJob.trip_id == trip_id)
                                         .order_by(PlanningJob.created_at.desc(), PlanningJob.job_id.desc()).limit(1))

    async def complete(self, messages, tools, *, json_object=False, max_output_tokens=None):
        reply = await self.client.complete(messages, tools, json_object=json_object, max_output_tokens=max_output_tokens)
        if not self.done:
            self.done = True
            # Uses the real preparation/engine and configured adapters; missing facts remain missing.
            if self.job_id is not None:
                await asyncio.to_thread(Worker(self.sessions, worker_id="assistant-live").run_once, job_id=self.job_id)
        return reply


async def run_case(sessions, case, client, *, dump_dir=None):
    case = resolve_case_dates(case, local_today())
    finish_job = case.get("finish_job_during_turn")
    expected_answer = case.get("check_visible_text", case.get("check_answer")) or {}
    with sessions.begin() as session:
        trip_id = prepare_case(session, case)
        conversation_id = prepare_history(session, trip_id, case.get("history", [] if finish_job else None))
        if finish_job:
            state = read_state(session, trip_id, OWNER)
            session.add(WorkflowRun(conversation_id=conversation_id, trip_id=trip_id, stage=state["stage"],
                                    waiting_for={}, versions=state["versions"]))
    preset = case.get("preset") or {}
    preset_diagnostics = None
    if preset.get("candidate") or preset.get("itinerary"):
        preset_diagnostics = await asyncio.to_thread(prepare_plan, sessions, trip_id, itinerary=bool(preset.get("itinerary")))
    if finish_job:
        client = FinishJobClient(client, sessions, trip_id)
    for index, message in enumerate(case["messages"], 1):
        if index in case.get("new_conversation_before_turns", []):
            if trip_id is None:
                raise ValueError("new_conversation_requires_existing_trip")
            conversation_id = None
        diagnostics = {"preset": preset_diagnostics}
        turn_checks = case.get("check_turns", {}).get(index, {})
        with sessions.begin() as session:
            trip = workspace.get_trip(session, trip_id, OWNER) if trip_id else None
            previous = trip.current_itinerary_version_id if trip else None
            response = await send_message(session, OWNER, SendMessage(conversation_id=conversation_id,
                trip_id=trip_id, event_id=uuid4().hex, text=message), client, diagnostics=diagnostics)
            trip_id = UUID(response["trip_id"]) if response["trip_id"] else None
            conversation_id = UUID(response["conversation_id"])
            checked_fields = set(turn_checks.get("direct_requirements", {}))
            if index == len(case["messages"]):
                checked_fields.update(expected_answer.get("direct_requirements", {}))
            if checked_fields and trip_id:
                document = requirements.current_document(session, workspace.get_trip(session, trip_id, OWNER))
                diagnostics["checked_requirements"] = {field: document[field] for field in checked_fields}
            if "traveler_note_count" in turn_checks:
                diagnostics["traveler_note_count"] = len(notes_for(session, trip_id)) if trip_id else 0
        if dump_dir is not None:
            dump_turn(dump_dir, case["name"], index, response, diagnostics)
        if turn_checks:
            if "traveler_note_count" in turn_checks and diagnostics["traveler_note_count"] != turn_checks["traveler_note_count"]:
                raise ValueError(f"answer_check_unexpected_traveler_note_count: turn {index}")
            check_answer(response, turn_checks, conditions=diagnostics.get("checked_requirements"))
        effects = ",".join(row["kind"] for row in response["applied"]) or "-"
        rejected = ",".join(row.get("reason", row.get("detail", "unknown")) for row in response["rejected"]) or "-"
        created = any(row.get("created") for row in response["applied"] if row["kind"] == "job")
        changed = response["itinerary_version_id"] != (str(previous) if previous else None)
        answer = response["display_text"].replace("\n", " ")[:80]
        print(redactor.clean(f"{case['name']}/{index} | {response['stage']} | {response['stop_reason']} | {effects} | {rejected} | {created} | {changed} | {answer}"))
        if index == len(case["messages"]) and (checks := case.get("check_basket")):
            with sessions() as session:
                trip = workspace.get_trip(session, trip_id, OWNER)
                basket = workspace.trip_view(session, trip).basket.model_dump()
                priorities = {row["item_id"]: priority for group in basket.values()
                              for priority, rows in group.items() for row in rows}
                for expected in checks:
                    identity = selected_item(session, expected)
                    if priorities.get(identity) != expected.get("priority"):
                        raise ValueError(f"basket_priority_mismatch: {identity}")
    if expected_answer:
        check_answer(response, expected_answer, conditions=diagnostics.get("checked_requirements"))
        print(f"{case['name']} | answer_check_passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", default="server/bianliang/assistant/live_cases.yaml")
    parser.add_argument("--dump-dir", type=Path, help="Write one redacted JSON diagnostic file per case and round")
    parser.add_argument("--only", help="Run only cases whose name contains this substring")
    args = parser.parse_args()
    path = Path(args.cases)
    if not path.is_file():
        path = ROOT / path
    cases = yaml.safe_load(path.read_text(encoding="utf-8"))["cases"]
    if args.only is not None:
        cases = [case for case in cases if args.only in case["name"]]
    if not cases:
        parser.exit(2, "no_cases_matched\n")
    client = OpenAICompatibleClient()
    if not all(os.environ.get(name) for name in ("TOURISM_LLM_BASE_URL", "TOURISM_LLM_API_KEY", "TOURISM_LLM_MODEL")):
        parser.exit(2, "model_not_configured\n")
    source_url = Settings().database_url
    try:
        with temporary_database() as engine:
            copy_public_catalog(source_url, engine)
            sessions = sessionmaker(engine, expire_on_commit=False)
            for case in cases:
                try:
                    asyncio.run(run_case(sessions, case, client, dump_dir=args.dump_dir))
                except Exception as error:
                    if args.dump_dir is not None:
                        dump_failure(args.dump_dir, case["name"], error)
                    print(f"{case['name']} | unavailable | preset_or_check_failed | - | - | False | False | 预置资料或联调执行不足，未视为通过")
    except Exception:
        parser.exit(1, "local_check_setup_failed\n")


if __name__ == "__main__":
    main()
