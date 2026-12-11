"""只读验收。请在 server/ 下运行，传入与 publish.py 相同的数据库参数。"""
import argparse
from datetime import date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from sqlalchemy import select

HERE = Path(__file__).resolve().parent
DAY = date(2026, 12, 11)


def load(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def run(database):
    os.environ["BL_DATABASE_URL"] = (database if "://" in database else
                                     f"postgresql+psycopg://bianliang@127.0.0.1:5433/{database}")
    sys.path.insert(0, str(Path.cwd()))
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from bianliang.content.api import router
    from bianliang.content.models import FactEvidence, ProgramTicketInclusion, Source
    from bianliang.db import SessionLocal
    from bianliang.planning.availability import available_on, available_program_inclusions
    from bianliang.planning.costs import candidate_costs
    from bianliang.planning.facts import Facts, load_facts

    for artifact in load("raw/manifest.json")["files"]:
        assert sha256((HERE / "raw" / artifact["file"]).read_bytes()).hexdigest() == artifact["sha256"], artifact["file"]
    expected = load("program_ticket_inclusion.json")["records"]
    sources = load("source.json")["records"]
    with SessionLocal() as session:
        facts = load_facts(session)
        for record in expected:
            key = record["inclusion_id"]
            row = session.get(ProgramTicketInclusion, key)
            assert row and row.publish_status == "published" and row.planning_status == "reference", key
            for field in ("program_id", "ticket_product_id", "inclusion_status", "evidence_note"):
                assert getattr(row, field) == record[field], (key, field)
            for field in ("effective_from", "effective_to"):
                value = datetime.fromisoformat(record[field]) if record[field] else None
                assert getattr(row, field) == value, (key, field)
            ids = set(session.scalars(select(FactEvidence.source_id).where(
                FactEvidence.object_type == "program_ticket_inclusion",
                FactEvidence.object_id == key,
                FactEvidence.publish_status == "published",
            )))
            assert ids == set(record["source_ids"]), (key, ids)
            for source_id in ids:
                source = facts["source"][source_id]
                assert source["planning_status"] == "reference" and available_on(source, DAY), source_id
            assert any(candidate["inclusion_id"] == key for candidate in
                       available_program_inclusions(Facts(facts), row.program_id, DAY)), key
        for source in sources:
            published = session.get(Source, source["source_id"])
            assert published and published.publish_status == "published" and published.url == source["url"], source

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        for check_day in (DAY, date(2026, 12, 14)):
            response = client.get(f"/api/v2/catalog/program:prg_wb_000004?date={check_day}")
            assert response.status_code == 200, response.text
            assert any(row["inclusion_status"] == "included_in_park_ticket"
                       and row["ticket_product_id"] is None
                       for row in response.json()["ticket_inclusions"]), response.text
    print(f"{len(expected)} 条票务关系、{len(sources)} 条新增来源及原文哈希通过；目录 API（12-11 / 12-14）已返回门票包含。")

    def estimate(place, program, held=None):
        activities = [
            {"activity_id": "park", "item_id": f"place:{place}", "kind": "visit", "date": str(DAY),
             "parent_activity_id": None},
            {"activity_id": "show", "item_id": f"program:{program}", "kind": "show", "date": str(DAY),
             "parent_activity_id": "park"},
        ]
        snapshot = {
            "date": str(DAY), "facts": facts,
            "document": {"party": {"value": {"size": 1, "breakdown": {"adult": 1}}}},
            "activity_details": {"park": {"place_id": place}, "show": {"program_id": program, "place_id": place}},
            "commitments": ([{"kind": "held_ticket", "ticket_product_id": held, "date": str(DAY)}] if held else []),
        }
        result = candidate_costs(snapshot, [{"date": str(DAY), "activities": activities, "transfers": []}])
        return {item["activity_id"]: item for item in result["items"]}

    qms = estimate("pl_wb_000001", "prg_wb_000004")
    assert qms["park"]["ticket_product_id"] == "tkt_d8_qms_day", qms
    assert qms["show"]["known"] and qms["show"]["amount_minor"] == 0, qms
    assert qms["show"]["reason"] == "included_in_park_ticket", qms
    djmh = estimate("pl_wb_000001", "prg_wb_000004", "tkt_d26_djmh_20261211")
    assert djmh["park"]["reason"] == "held_ticket" and djmh["park"]["ticket_product_id"] == "tkt_d26_djmh_20261211", djmh
    assert djmh["show"]["amount_minor"] == 0 and djmh["show"]["reason"] == "included_in_park_ticket", djmh
    wall = estimate("pl_wb_000010", "prg_wb_000069", "tkt_f16_wss_pass")
    assert wall["park"]["reason"] == "held_ticket" and wall["park"]["ticket_product_id"] == "tkt_f16_wss_pass", wall
    assert wall["show"]["amount_minor"] != 0 and wall["show"].get("reason") != "included_in_park_ticket", wall
    print(f"费用试算通过。王员外招婿 0 元（{qms['show']['reason']}），微梦大梁门不免收"
          f"（amount_minor={wall['show']['amount_minor']}，reason={wall['show'].get('reason')}）。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    run(parser.parse_args().database)
