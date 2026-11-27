from collections import defaultdict
from datetime import date

from bianliang.content.repo import changed_regular_sessions

from sqlalchemy import literal, or_, select, union_all

from bianliang.content.models import CatalogItem, Food, Place, ShowSession, Vendor

ITEM_TARGETS = {"place": (Place, Place.place_id), "vendor": (Vendor, Vendor.vendor_id), "food": (Food, Food.food_id)}


def activity_references(activity):
    place = activity.get("place") or {}
    vendor = activity.get("selected_vendor") or {}
    dining = activity.get("dining") or {}
    references = {
        ("catalog", activity.get("item_id")), ("session", activity.get("session_id")),
        ("place", activity.get("place_id")), ("place", place.get("place_id")), ("place", vendor.get("place_id")),
        ("vendor", activity.get("vendor_id")), ("vendor", vendor.get("vendor_id")), ("vendor", dining.get("vendor_id")),
        ("food", activity.get("food_id")),
    }
    references.update((ref.get("object_type"), ref.get("object_id")) for ref in activity.get("evidence", []))
    return {(kind, identity) for kind, identity in references if identity and kind in (*ITEM_TARGETS, "catalog", "session")}


def withdrawn_item_targets(kind, identities):
    model, target_id = ITEM_TARGETS[kind]
    catalog_rows = select(CatalogItem.item_id).where(getattr(CatalogItem, target_id.key) == target_id)
    return select(literal(kind), target_id).where(target_id.in_(identities), or_(
        model.publish_status != "published",
        catalog_rows.where(CatalogItem.publish_status != "published").exists()
        & ~catalog_rows.where(CatalogItem.publish_status == "published").exists(),
    ))


def withdrawn_references(session, identities_by_kind):
    queries = []
    for kind, identities in identities_by_kind.items():
        if kind == "session":
            queries.append(select(literal(kind), ShowSession.session_id).where(ShowSession.session_id.in_(identities), or_(
                ShowSession.publish_status != "published", ShowSession.business_status.in_(("cancelled", "superseded")),
            )))
        elif kind == "catalog":
            queries.append(select(literal(kind), CatalogItem.item_id).where(
                CatalogItem.item_id.in_(identities), CatalogItem.item_type.in_(ITEM_TARGETS),
                CatalogItem.publish_status != "published",
            ))
        else:
            queries.append(withdrawn_item_targets(kind, identities))
    return set(session.execute(union_all(*queries))) if queries else set()


def withdrawn_activities(session, days, states):
    references_by_activity = {
        row["activity_id"]: activity_references(row) for day in days for row in day["activities"]
        if states.get(row["activity_id"], {}).get("state", "pending") == "pending"
    }
    identities_by_kind = defaultdict(set)
    for references in references_by_activity.values():
        for kind, identity in references:
            identities_by_kind[kind].add(identity)
    withdrawn = withdrawn_references(session, identities_by_kind)
    result = [{"activity_id": identity, "reason": "regular_show_schedule_changed"}
              for day in days for identity in changed_regular_sessions(session, date.fromisoformat(day["date"]),
                  [row for row in day["activities"] if row["activity_id"] in references_by_activity])]
    for activity_id, references in references_by_activity.items():
        kinds = {kind for kind, _ in references & withdrawn}
        if "session" in kinds:
            result.append({"activity_id": activity_id, "reason": "session_withdrawn"})
        if kinds - {"session"}:
            result.append({"activity_id": activity_id, "reason": "item_withdrawn"})
    return result
