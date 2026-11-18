import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path


PACKAGE = Path(__file__).resolve().parent
INVENTORY = PACKAGE.parents[1] / "mvp" / "inventory-2026-10-25.json"
SOURCE_PRIORITY = {"official_website": 0, "travel_platform": 1, "directory": 2, "traveler_experience": 3}


def build(csv_path, places):
    places_by_id = {row.get("place_id", row.get("fact_id")): row for row in places
                    if row.get("kind", "place") == "place"}
    grouped = defaultdict(list)
    with csv_path.open(encoding="utf-8-sig", newline="") as source:
        for row in csv.DictReader(source):
            place_id = row["subject_id"]
            minimum, maximum = int(row["min_minutes"]), int(row["max_minutes"])
            if (places_by_id[place_id]["name"] != row["name"] or row["status"] != "reference_range"
                    or not 0 < minimum <= maximum <= 1440 or not row["evidence_quote"].strip()
                    or not row["source_url"].startswith(("https://", "http://"))):
                raise ValueError(f"Invalid duration reference for {place_id}")
            grouped[place_id].append({"min_minutes": minimum, "max_minutes": maximum, **{
                field: row[field] for field in ("source_level", "source_url", "evidence_quote", "raw_path", "sha256", "section_heading")
            }})
    records = []
    for place_id, sources in sorted(grouped.items()):
        sources.sort(key=lambda row: SOURCE_PRIORITY[row["source_level"]])
        selected = sources[0]
        place = places_by_id[place_id]
        records.append({"object_id": place_id, "operation": "update",
                        "base_revision": place.get("revision", place.get("version")),
                        "payload": {"suggested_stay_range": {
                            "min_minutes": selected["min_minutes"], "max_minutes": selected["max_minutes"],
                            "status": "reference_range", "sources": sources,
                        }}})
    return {"records": records}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("csv", type=Path)
    parser.add_argument("--places", type=Path, default=INVENTORY)
    parser.add_argument("--output", type=Path, default=PACKAGE / "place.json")
    args = parser.parse_args()
    places = json.loads(args.places.read_text(encoding="utf-8"))
    if isinstance(places, dict):
        places = places.get("records", places.get("places"))
    result = build(args.csv, places)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
