"""在 server/ 下只读核验 D36，参数与 publish.py 的数据库参数相同。"""
import argparse
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path.cwd()))
from bianliang.content.show_schedule import sessions_on
from bianliang.planning.availability import available_program_inclusions, confirmed_closed
from bianliang.planning.facts import Facts, load_facts
from bianliang.planning.opening_checks import place_hours
from scripts.make_bundle import normalized_snapshot, validate_directory, verify_archives

HERE = Path(__file__).resolve().parent
PARK = "pl_wb_000003"
QINGYUAN = {
    "prg_hist_qms_program_063": "10:55 15:40",
    "prg_hist_qms_program_088": "11:50 14:30",
    "prg_hist_qms_program_090": "12:10",
    "prg_hist_qms_program_150": "20:40",
    "prg_wb_000004": "11:45 14:30 17:15",
    "prg_wb_000005": "10:50 15:30",
    "prg_wb_000006": "10:00 16:40",
    "prg_wb_000008": "21:20",
}
KAIFENGFU = {
    "prg_wb_000021": "09:30",
    "prg_wb_000025": "11:00 14:30",
    "prg_wb_000029": "14:00",
}


def verify_records(facts):
    records = validate_directory(HERE)
    assert len(records) == 35
    for (kind, key), (_, revision, payload) in records.items():
        row = facts.get(kind, key)
        assert row and row["publish_status"] == "published" and row["revision"] == (revision or 0) + 1, key
        actual = normalized_snapshot(kind, row)
        for field, value in normalized_snapshot(kind, payload).items():
            if field == "source_ids":
                ids = {e["source_id"] for e in facts.find("evidence", object_type=kind, object_id=key)
                       if e["publish_status"] == "published"}
                assert set(value) <= ids, (key, ids)
                if kind == "program_ticket_inclusion":
                    assert ids == set(value), (key, ids)
            else:
                assert actual[field] == value, (key, field, actual[field], value)
    assert facts.get("regular_show_session", "regshow_d29_zkpc_003")["source_id"] == "src_d35_002"


def verify_day(facts, day):
    for program, times in (QINGYUAN | KAIFENGFU).items():
        rows, problem = sessions_on(facts, program, day)
        assert not problem, (day, program, problem)
        assert sorted(row["starts_at"][11:16] for row in rows) == times.split(), (day, program, rows)
    hours = {row["segment"]: row for row in facts.opening(PARK, day)}
    daytime, night = hours[1], hours[2]
    assert not daytime["closed"] and daytime["opens_at"].strftime("%H:%M") == "07:30"
    assert daytime["closes_at"].strftime("%H:%M") == "17:30"
    assert place_hours(facts, PARK, day, {"start": "09:00", "end": "12:00"}) is None
    evening = place_hours(facts, PARK, day, {"start": "18:00", "end": "21:00"})
    if day.day == 13:
        assert not night["closed"] and evening is None
    else:
        assert confirmed_closed(facts, night, day) and evening["reason"] == "outside_hours"
    for program in QINGYUAN:
        key = "pti_20261211_" + program.removeprefix("prg_")
        assert any(r["inclusion_id"] == key and r["inclusion_status"] == "included_in_park_ticket"
                   for r in available_program_inclusions(facts, program, day)), (day, key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    db = parser.parse_args().database
    url = db if "://" in db else f"postgresql+psycopg://bianliang@127.0.0.1:5433/{db}"
    verify_archives(HERE)
    with Session(create_engine(url)) as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        facts = Facts(load_facts(session))
    verify_records(facts)
    history, problem = sessions_on(facts, "prg_wb_000025", date(2026, 12, 12))
    assert not problem and sorted(r["starts_at"][11:16] for r in history) == ["11:00", "14:30", "17:30"]
    assert {r["source_id"] for r in history} == {"src_d35_002"}
    for number in range(13, 27):
        verify_day(facts, date(2026, 12, number))
    print("归档、35 条记录及来源通过；历史三场保留，12-13 至 12-26 每日清园 14 场、开封府 4 场、清园 8 条门票归属有效。")
    print("开封府 12-13 日夜场均开放，12-14 起仅夜场暂停，日场 07:30–17:30。")


if __name__ == "__main__":
    main()
