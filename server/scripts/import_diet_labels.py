import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bianliang.content.models import Food

DATA = Path(__file__).resolve().parents[1] / "bianliang/content/data/food_diet_labels.json"


def import_diet_labels(session):
    records = json.loads(DATA.read_text(encoding="utf-8"))
    found = set(session.scalars(select(Food.food_id).where(Food.food_id.in_(records))))
    updated = 0
    for food_id in sorted(found):
        labels = {field: records[food_id][field] for field in ("tags", "basis", "note")}
        result = session.execute(update(Food.__table__).where(Food.food_id == food_id,
            Food.diet_labels.is_distinct_from(labels)).values(diet_labels=labels, updated_at=Food.updated_at))
        updated += result.rowcount
    return updated, sorted(records.keys() - found)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Import dish ingredient labels")
    parser.add_argument("database_url")
    with Session(create_engine(parser.parse_args().database_url)) as session, session.begin():
        updated, missing = import_diet_labels(session)
    print(f"updated={updated} missing_food_ids={missing}")
