import argparse
import json
from collections import Counter
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from bianliang.content.maintenance.errors import MaintenanceError
from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set
from bianliang.planning.availability import available_prices
from bianliang.planning.facts import load_facts
from bianliang.planning.meal_candidates import _available_ranked_candidates
from bianliang.planning.meal_rankings import SIGNATURE_DISHES
from bianliang.planning.prepare import Preparation


DIRECTORY = Path(__file__).resolve().parent
DATABASE_URL = "postgresql+psycopg://bianliang@127.0.0.1:5433/bianliang_d20"
DAY = date(2026, 11, 26)


def counts(session):
    preparation = Preparation("d20-audit", [], {}, {}, DAY, load_facts(session), None)
    result = {}
    for meal in preparation.effective_meals:
        if meal["meal"] not in ("lunch", "dinner"):
            continue
        pairs = _available_ranked_candidates(
            preparation, meal, value=lambda document, name, default: default,
            diet_issues=lambda document, vendor: [],
        )
        dishes = {dish.name: sorted(vendor for vendor, food in pairs if dish.food_id == food)
                  for dish in SIGNATURE_DISHES}
        result[meal["meal"]] = {"vendors": sorted({vendor for vendor, _ in pairs}), "dishes": dishes}
    return result


def import_bundle(session, *, replay=False):
    records = [record for path in sorted(DIRECTORY.glob("*.json"))
               for record in parse_file(path.read_bytes(), path.stem)]
    change_set = create_change_set(session, records, title="D20 晚饭门店" + ("复导" if replay else ""),
                                   source_note="公开营业与菜品参考、演示后端高德 POI")
    validate_change_set(session, change_set.change_set_id)
    changes = changes_for(session, change_set.change_set_id)
    result = {
        "id": str(change_set.change_set_id), "status": change_set.status,
        "records": dict(Counter(kind for kind, _ in records)),
        **{level: [{"object_type": row.object_type, "object_id": row.object_id, **issue}
                   for row in changes for issue in row.validation[level]]
           for level in ("errors", "warnings")},
    }
    if replay:
        assert result["errors"] and result["status"] == "draft", "复导校验未拒绝"
        try:
            publish(session, change_set.change_set_id)
        except MaintenanceError as error:
            assert error.status_code == 409 and error.body["detail"] == "change_set_not_validated"
            result["publish_refused"] = {"status_code": error.status_code, **error.body}
        else:
            raise AssertionError("复导不应发布")
    elif not result["errors"]:
        published, _ = publish(session, change_set.change_set_id)
        result["status"] = published.status
    return result


def check_published_stores(session, after):
    preparation = Preparation("d20-audit", [], {}, {}, DAY, load_facts(session), None)
    facts = preparation.facts
    new = json.loads((DIRECTORY / "vendor.json").read_text())["records"]
    locations = set()
    for record in new:
        vendor_id = record["vendor_id"]
        vendor = facts.get("vendor", vendor_id)
        for field in ("meal_periods", "price_band_text", "external_poi_id", "validation_status"):
            if field in record:
                assert vendor[field] == record[field], (vendor_id, field)
        if record.get("operation") == "update":
            assert vendor["revision"] == record["base_revision"] + 1
            continue
        place = facts.get("place", vendor["place_id"])
        assert place["coordinate_system"] == "gcj02" and place["validation_status"] == "unverified"
        assert place["external_poi_id"] == vendor["external_poi_id"]
        assert place["external_poi_id"] not in locations
        locations.add(place["external_poi_id"])
        assert vendor_id in after["dinner"]["vendors"]
        item = facts.get("catalog", f"vendor:{vendor_id}")
        assert item["publish_status"] == "published" and item["title"] == place["name"]
        assert not item["media"] and 30 <= len(item["summary"]) <= 60
        prices = available_prices(facts, "vendor", vendor_id, DAY)
        assert len(prices) == 1 and prices[0]["unit"] == "person" and prices[0]["amount_minor"] > 0
    return {"places_cards_dinner_person_prices": len(locations)}


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--publish", action="store_true")
    mode.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    engine = create_engine(DATABASE_URL)
    with Session(engine) as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        before = counts(session)
    output = {"business_date": DAY.isoformat(), "before": before}
    if args.publish:
        with Session(engine) as session, session.begin():
            output["publication"] = import_bundle(session)
    if args.replay or (args.publish and output["publication"]["status"] == "published"):
        with Session(engine) as session:
            output["after"] = counts(session)
            output["visibility"] = check_published_stores(session, output["after"])
            output["replay"] = import_bundle(session, replay=True)
            session.rollback()
            assert counts(session) == output["after"], "复导后候选发生变化"
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return int(args.publish and output["publication"]["status"] != "published")


if __name__ == "__main__":
    raise SystemExit(main())
