import argparse
import json
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo


PACKAGE = Path(__file__).resolve().parent
FIRST_DAY = date(2026, 11, 19)
DAY = timedelta(days=1)
ZONE = ZoneInfo("Asia/Shanghai")
FACT = {
    "planning_status": "reference",
    "validation_status": "unverified",
    "rights_status": "internal_only",
    "business_status": "unknown",
    "is_demo": False,
}


def read_evidence(name):
    return json.loads((PACKAGE / "evidence" / name).read_text(encoding="utf-8"))


def at(day, clock=time.min):
    return datetime.combine(day, clock, ZONE).isoformat()


def source_record(source_id, evidence, collected_at):
    digest = sha256(evidence["excerpt"].encode("utf-8")).hexdigest()
    return {
        **FACT,
        "source_id": source_id,
        "source_type": "public_web",
        "name": evidence["name"],
        "publisher": evidence["publisher"],
        "url": evidence["url"],
        "collected_at": collected_at,
        "observed_at": collected_at,
        "locator": f"evidence/observations.json#{source_id}; SHA256={digest}",
    }


def session_record(schedule, day, collected_at):
    starts_at = at(day, time.fromisoformat(schedule["clock"]))
    program_id = schedule["program_id"]
    stage_id = schedule["stage_place_id"]
    digest = sha256(f"{program_id}|{stage_id}|{starts_at}".encode()).hexdigest()[:20]
    note = "按平台参考时刻排入演示周，出发前以景区当日公示为准。"
    return {
        **FACT,
        "session_id": f"show_d6_{digest}",
        "program_id": program_id,
        "stage_place_id": stage_id,
        "business_date": day.isoformat(),
        "starts_at": starts_at,
        "ends_at": None,
        "source_ids": schedule["source_ids"],
        "observed_at": collected_at,
        "effective_from": at(day),
        "effective_to": at(day + DAY),
        "planning_note": note + schedule.get("ticket_note", ""),
    }


def build(output):
    observations = read_evidence("observations.json")
    collected_at = observations["collected_at"]
    records = {
        "source": [source_record(source_id, evidence, collected_at)
                   for source_id, evidence in sorted(observations["sources"].items())],
        "show_session": [session_record(schedule, FIRST_DAY + offset * DAY, collected_at)
                         for offset in range(7) for schedule in observations["schedules"]],
    }
    output.mkdir(parents=True, exist_ok=True)
    for kind, rows in records.items():
        (output / f"{kind}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", nargs="?", type=Path, default=PACKAGE)
    build(parser.parse_args().output)
