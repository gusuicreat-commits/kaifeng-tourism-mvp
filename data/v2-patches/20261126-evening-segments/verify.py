import argparse
import hashlib
import json
import re
import runpy
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set
from bianliang.content.opening import local_datetime
from bianliang.planner.contract import PlannerInput
from bianliang.planner.solver import solve
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.prepare import prepare
from bianliang.planning.review import review
from bianliang.planning.transfers import FixtureTransferProvider
from tests.planning_helpers import document, entries


DIRECTORY = Path(__file__).resolve().parent
COUNTS = runpy.run_path(str(DIRECTORY.parent / "20261125-dinner-vendors" / "verify.py"))["counts"]
DATES = (date(2026, 11, 26), date(2026, 11, 28), date(2026, 12, 20))
BOUNDARY_DATES = (date(2026, 11, 25), date(2027, 1, 1))
SCENIC_NAMES = {"开封府", "铁塔景区", "中国翰园碑林", "天波杨府", "龙亭景区", "清明上河园", "万岁山武侠城"}
NIGHT_MARKET = "pl_wb_000015"
DINNER_VENDOR = "ven_wb_000001"


def bundle():
    return [record for kind in ("source", "regular_opening_rule")
            for record in parse_file((DIRECTORY / f"{kind}.json").read_bytes(), kind)]


def verify_evidence():
    manifest = json.loads((DIRECTORY / "raw/manifest.json").read_text())
    files = {row["path"]: row for row in manifest["files"]}
    for path, record in files.items():
        actual = hashlib.sha256((DIRECTORY / path).read_bytes()).hexdigest()
        assert actual == record["sha256"], path
    for evidence in manifest["sources"].values():
        contents = (DIRECTORY / evidence["path"]).read_text()
        if evidence.get("archive_vendor_id"):
            contents = next(row["excerpt"] for row in json.loads(contents)
                            if row["vendor_id"] == evidence["archive_vendor_id"])
        assert evidence["excerpt"] in contents, evidence
    sources = {record["source_id"] for kind, record in bundle() if kind == "source"}
    assert sources == manifest["sources"].keys()
    for kind, record in bundle():
        if kind == "regular_opening_rule":
            evidence = manifest["rules"][record["regular_rule_id"]]
            assert set(record.get("source_ids", [])) == set(evidence["source_ids"])
            assert all(path in files for path in evidence["paths"]), evidence
    return len(files)


def import_bundle(session, *, replay=False, commit_requested=False):
    records = bundle()
    change_set = create_change_set(session, records, title="D22 营业时间" + ("复导" if replay else ""),
                                   source_note="D22 原文及 SHA-256 见 raw/manifest.json")
    validate_change_set(session, change_set.change_set_id)
    changes = changes_for(session, change_set.change_set_id)
    result = {"id": str(change_set.change_set_id), "status": change_set.status,
              "records": dict(Counter(kind for kind, _ in records))}
    for level in ("errors", "warnings"):
        result[level] = [{"object_type": row.object_type, "object_id": row.object_id, **issue}
                         for row in changes for issue in row.validation[level]]
    if replay:
        assert result["errors"] and result["status"] == "draft", result
        try:
            publish(session, change_set.change_set_id)
        except MaintenanceError as error:
            assert error.status_code == 409 and error.body["detail"] == "change_set_not_validated"
            result["publish_refused"] = {"status_code": error.status_code, **error.body}
        else:
            raise AssertionError("复导不应发布")
    elif commit_requested and not result["errors"]:
        published, _ = publish(session, change_set.change_set_id)
        result["status"] = published.status
    return result


def windows(facts, place_id, day):
    results = []
    for rule in facts.opening(place_id, day):
        results.append({field: local_datetime(rule[field]).isoformat() if rule.get(field) else None
                        for field in ("opens_at", "closes_at", "last_entry_at")} |
                       {field: rule.get(field) for field in
                        ("segment", "basis", "closed", "rule_ids", "ticket_required", "ticket_scope")})
    return results


def read_state(session):
    session.execute(text("SET TRANSACTION READ ONLY"))
    facts = Facts(load_facts(session))
    changed_places = {record["place_id"] for kind, record in bundle()
                      if kind == "regular_opening_rule" and "place_id" in record}
    vendor_places = {row["place_id"]: row["vendor_id"] for row in facts.rows["vendor"].values()}
    checked = changed_places | vendor_places.keys()
    places = {place_id: {"name": row["name"], "vendor_id": vendor_places.get(place_id),
                         "days": {day.isoformat(): windows(facts, place_id, day) for day in DATES}}
              for place_id, row in sorted(facts.rows["place"].items())
              if place_id in checked or "夜市" in row["name"] or row["name"] in SCENIC_NAMES}
    boundary = {place_id: {day.isoformat(): [
        {key: value for key, value in span.items() if key != "rule_ids"}
        for span in windows(facts, place_id, day)] for day in BOUNDARY_DATES}
        for place_id in sorted(changed_places)}
    return {"counts": COUNTS(session), "places": places, "boundary_windows": boundary}


def check_changes(before, after):
    market_ids = [place_id for place_id, row in before["places"].items() if "夜市" in row["name"]]
    assert all(before["places"][place_id] == after["places"][place_id] for place_id in market_ids)
    assert before["boundary_windows"] == after["boundary_windows"]
    assert before["counts"]["lunch"] == after["counts"]["lunch"]
    assert set(before["counts"]["dinner"]["vendors"]) <= set(after["counts"]["dinner"]["vendors"])
    day_rows = after["places"][NIGHT_MARKET]["days"]
    for day in DATES:
        span, = day_rows[day.isoformat()]
        assert span["opens_at"] == f"{day}T18:30:00+08:00"
        assert span["closes_at"] == f"{day + timedelta(days=1)}T02:00:00+08:00"
    for kind, record in bundle():
        if kind != "regular_opening_rule" or record.get("segment") != 2:
            continue
        for day in DATES:
            spans = after["places"][record["place_id"]]["days"][day.isoformat()]
            assert [span["segment"] for span in spans] == [1, 2], spans
            assert spans[-1]["opens_at"] == f'{day}T{record["opens_time"]}:00+08:00', spans
            assert spans[-1]["closes_at"] == f'{day}T{record["closes_time"]}:00+08:00', spans
            assert spans[-1]["ticket_required"] == record.get("ticket_required"), spans
            assert spans[-1]["ticket_scope"] == record.get("ticket_scope"), spans
            if record.get("ticket_required") is not True:
                assert [spans[0]] == before["places"][record["place_id"]]["days"][day.isoformat()]


def night_market_plan(session):
    session.execute(text("SET TRANSACTION READ ONLY"))
    day = DATES[0]
    scenic = "pl_wb_000005"
    selected = [(f"place:{scenic}", "must"), (f"place:{NIGHT_MARKET}", "must"),
                (f"vendor:{DINNER_VENDOR}", "must")]
    doc = document(
        dates={"start_date": str(day), "end_date": str(day)},
        day_windows={"default": {"start": "15:00", "end": "23:00"}, "overrides": {}},
        start_point={"place_id": scenic, "label": "大相国寺", "coordinate_system": "unknown"},
        end_point={"place_id": NIGHT_MARKET, "label": "西司夜市", "coordinate_system": "unknown"},
        visit_durations={item_id: {"minutes": minutes} for (item_id, _), minutes in
                         zip(selected, (60, 45, 45), strict=True)},
        meal_authorizations={"meals": [{"date": str(day), "meal": "dinner", "stay_min": 45,
                                       "window": {"start": "17:30", "end": "20:00"}}],
                             "snack_substitutions": []},
    )
    transfers = FixtureTransferProvider(default_minutes=12)
    snapshot = prepare("d22-night-market", entries(session, selected), doc, ["play", "eat"],
                       day, load_facts(session), transfers)
    assert snapshot["business_result"] is None, snapshot["gaps"]
    result = solve(PlannerInput.model_validate(snapshot["planner_input"]))
    assert result.status == "feasible", result
    verdict = review(snapshot, result.schedule)
    assert verdict["confirmable"], verdict
    activities = {activity["activity_id"]: activity for activity in snapshot["activities"]}
    scheduled = [{"activity_id": row.activity_id, "start": row.start, "end": row.end,
                  "kind": activities[row.activity_id]["kind"],
                  "detail": snapshot["activity_details"][row.activity_id]}
                 for row in result.schedule if row.activity_id in activities]
    market = next(row for row in scheduled if row["detail"].get("place_id") == NIGHT_MARKET)
    assert 18 * 60 + 30 <= market["start"] < market["end"] <= 23 * 60, market
    dinner = next(row for row in scheduled if row["detail"].get("vendor_id") == DINNER_VENDOR)
    assert 17 * 60 + 30 <= dinner["start"] < dinner["end"] <= 20 * 60, dinner
    assert dinner["detail"]["opening_rule_id"] == "regular_d22_first_2_001", dinner
    assert any(row["detail"].get("place_id") == scenic for row in scheduled), scheduled
    return {"status": result.status, "review": verdict, "schedule": scheduled,
            "transport": "FixtureTransferProvider, 12 minutes per transfer"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("database", help="restored D22 validation database")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--publish", action="store_true")
    mode.add_argument("--validate", action="store_true")
    mode.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"bianliang_d22(?:_[a-z0-9]+)*", args.database):
        parser.error("expected the D22 copy or a D22 copy with a suffix")
    engine = create_engine(f"postgresql+psycopg://bianliang@127.0.0.1:5433/{args.database}")
    output = {"evidence_files": verify_evidence()}
    with Session(engine) as session:
        output["before"] = read_state(session)
    if args.publish or args.validate:
        with Session(engine) as session:
            output["publication"] = import_bundle(session, commit_requested=args.publish)
            if args.publish and output["publication"]["status"] == "published":
                session.commit()
            else:
                session.rollback()
    if args.replay or (args.publish and output["publication"]["status"] == "published"):
        with Session(engine) as session:
            output["after"] = read_state(session)
        if args.publish:
            check_changes(output["before"], output["after"])
        with Session(engine) as session:
            output["plan"] = night_market_plan(session)
        with Session(engine) as session:
            output["replay"] = import_bundle(session, replay=True)
            session.rollback()
        with Session(engine) as session:
            assert read_state(session) == output["after"], "复导改变了已发布状态"
    print(json.dumps(output, ensure_ascii=False, indent=2))
    expected = "published" if args.publish else "validated"
    return int((args.publish or args.validate) and output["publication"]["status"] != expected)


if __name__ == "__main__":
    raise SystemExit(main())
