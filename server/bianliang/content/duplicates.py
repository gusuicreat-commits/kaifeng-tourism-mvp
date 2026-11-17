from collections import defaultdict
import re

from sqlalchemy import select

from bianliang.content import models as m

TITLE_TRANSLATION = str.maketrans({
    **{chr(code): chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)},
    "\u3000": " ", "《": "", "》": "",
})


def duplicate_groups(items):
    groups, bracket_groups = defaultdict(list), defaultdict(list)
    for item in items:
        title = item["title"].translate(TITLE_TRANSLATION).strip()
        entry = {"item_id": item["item_id"], "source_ids": sorted(set(item["source_ids"]))}
        groups[item["item_type"], title, item["place_id"]].append(entry)
        stripped = title
        while (next_title := re.sub(r"\([^()]*\)", "", stripped)) != stripped:
            stripped = next_title
        bracket_groups[item["item_type"], stripped.strip()].append((entry, stripped != title, item["place_id"]))
    result = []
    for (kind, title, place_id), entries in groups.items():
        if len(entries) > 1:
            result.append({"item_type": kind, "normalized_title": title, "place_id": place_id,
                           "items": sorted(entries, key=lambda item: item["item_id"])})
    known = {tuple(item["item_id"] for item in group["items"]) for group in result}
    for (kind, title), entries in bracket_groups.items():
        entries.sort(key=lambda row: row[0]["item_id"])
        key = tuple(row[0]["item_id"] for row in entries)
        if title and len(entries) > 1 and any(row[1] for row in entries) and key not in known:
            places = {row[2] for row in entries}
            result.append({"item_type": kind, "normalized_title": title,
                           "place_id": next(iter(places)) if len(places) == 1 else None,
                           "items": [row[0] for row in entries]})
    return sorted(result, key=lambda row: (row["item_type"], row["normalized_title"], row["place_id"] or ""))


def possible_duplicates(session):
    targets = {"place": m.Place, "program": m.Program, "food": m.Food, "vendor": m.Vendor}
    records = []
    for item in session.scalars(select(m.CatalogItem).where(m.CatalogItem.publish_status == "published")):
        row = session.get(targets[item.item_type], getattr(item, item.item_type + "_id"))
        sources = session.scalars(select(m.FactEvidence.source_id).where(
            m.FactEvidence.object_type == item.item_type,
            m.FactEvidence.object_id == getattr(item, item.item_type + "_id"), m.FactEvidence.publish_status == "published",
        ))
        records.append({"item_id": item.item_id, "item_type": item.item_type, "title": item.title,
                        "place_id": getattr(row, "place_id", None) if item.item_type != "place" else None,
                        "source_ids": list(sources)})
    return duplicate_groups(records)
