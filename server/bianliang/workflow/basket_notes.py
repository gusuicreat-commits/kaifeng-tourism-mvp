from collections import defaultdict
from hashlib import sha256
import re
from unicodedata import normalize

from sqlalchemy import case, func, or_, select

from bianliang.content.models import CatalogItem, Food, Place, Program, Vendor
from bianliang.workflow.models import AgentTurn
from bianliang.workspace.models import BasketItem


ITEM_KEYED_FIELDS = ("visit_durations", "session_preferences", "day_assignments")
GENERIC_SUFFIXES = ("景区", "公园", "博物馆")
NOTE_BREAKS = re.compile(r"(?:想要|希望|打算|计划|照着|按照|对照|一起|记得|可以|不要|一下|想|陪|带)")
GENERIC_FRAGMENTS = {"时间", "注意", "提前", "准备", "安排", "建议", "合适", "拍照", "照片"}


def normalized(text):
    return normalize("NFKC", text).strip().casefold()


def name_forms(title, aliases):
    forms = {}
    for label in filter(None, (title, *aliases)):
        name = normalized(label)
        if len(name) < 2 or name == "开封":
            continue
        forms[name] = 2
        for suffix in GENERIC_SUFFIXES:
            core = name.removesuffix(suffix).rstrip()
            if 2 <= len(core) < len(name) and core != "开封":
                forms.setdefault(core, 1)
    return forms


def catalog_names(session, noted_ids):
    return session.execute(select(CatalogItem.item_id, CatalogItem.title,
                                  func.coalesce(Program.aliases, Food.aliases, Place.aliases))
        .outerjoin(Program, CatalogItem.program_id == Program.program_id)
        .outerjoin(Food, CatalogItem.food_id == Food.food_id)
        .outerjoin(Vendor, CatalogItem.vendor_id == Vendor.vendor_id)
        .outerjoin(Place, Place.place_id == func.coalesce(CatalogItem.place_id, Vendor.place_id))
        .where(or_(CatalogItem.publish_status == "published", CatalogItem.item_id.in_(noted_ids))))


def mentioned_items(text, names):
    spans = defaultdict(dict)
    for item_id, forms in names.items():
        for name, specificity in forms.items():
            if name not in text:
                continue
            left = r"(?<![a-z0-9])" if name[0].isascii() and name[0].isalnum() else ""
            right = r"(?![a-z0-9])" if name[-1].isascii() and name[-1].isalnum() else ""
            for match in re.finditer(left + re.escape(name) + right, text):
                spans[match.span()][item_id] = specificity
    mentioned = set()
    for (start, end), items in spans.items():
        if any(left <= start and end <= right and (left, right) != (start, end) for left, right in spans):
            continue
        strongest = max(items.values())
        winners = [item_id for item_id, specificity in items.items() if specificity == strongest]
        if len(winners) == 1:
            mentioned.update(winners)
    return mentioned


def involved_items(result, calls):
    involved = defaultdict(list)

    def record(item_id, reason):
        if isinstance(item_id, str) and reason not in involved[item_id]:
            involved[item_id].append(reason)

    for change in result.interest_changes:
        record(change.item_id, "interest_changes.item_id")
    for change in result.requirement_changes:
        if change.field in ITEM_KEYED_FIELDS and change.state == "value" and isinstance(change.value, dict):
            for item_id in change.value:
                record(item_id, f"requirement_changes.{change.field}")
    for group in result.groups:
        record(group.premise.item_id, "groups.premise.item_id")
    for call in calls:
        if isinstance(call["arguments"], dict):
            record(call["arguments"].get("item_id"), f"tool:{call['name']}")
    return involved


def answer_mentions_note(answer, note, names):
    if not answer:
        return False
    cleaned = normalized(note)
    for name in sorted(names, key=len, reverse=True):
        cleaned = cleaned.replace(name, " ")
    for fragment in re.findall(r"[^\W_]+", NOTE_BREAKS.sub(" ", cleaned)):
        if len(fragment) < 2:
            continue
        if fragment not in GENERIC_FRAGMENTS and fragment in answer:
            return True
        if re.fullmatch(r"[\u3400-\u9fff]+", fragment):
            if any(fragment[index:index + 3] in answer for index in range(len(fragment) - 2)):
                return True
            if any(edge not in GENERIC_FRAGMENTS and edge in answer for edge in (fragment[:2], fragment[-2:])):
                return True
    return False


def active_notes(session, trip_id):
    if trip_id is None:
        return []
    groups = case({"play": 0, "eat": 1}, value=BasketItem.interest_group)
    priorities = case({"must": 0, "want": 1, "backup": 2}, value=BasketItem.priority)
    return session.execute(select(BasketItem.item_id, CatalogItem.title, BasketItem.note).join(CatalogItem).where(
        BasketItem.trip_id == trip_id, BasketItem.removed_at.is_(None), BasketItem.note.is_not(None)
    ).order_by(groups, priorities, BasketItem.rank.asc().nullslast(), BasketItem.added_revision, BasketItem.item_id)).all()


def reminders_for(session, run_id, notes, text, outcome, visible_answer):
    notes = [row for row in notes if row.note.strip()]
    if not notes:
        return []
    names = {item_id: name_forms(title, aliases or ())
             for item_id, title, aliases in catalog_names(session, [row.item_id for row in notes])}
    involved = involved_items(outcome.result, outcome.tool_calls)
    for item_id in mentioned_items(normalized(text), names):
        involved[item_id].append("message_name")
    if not any(row.item_id in involved for row in notes):
        return []
    seen = {(entry["item_id"], entry["note_digest"]) for entries in session.scalars(
        select(AgentTurn.applied["basket_note_reminders"]).where(
            AgentTurn.run_id == run_id, AgentTurn.applied.has_key("basket_note_reminders")
        )) for entry in entries}
    answer = normalized(visible_answer or "") if outcome.stop_reason == "final" else ""
    reminders = []
    for item_id, title, note in notes:
        if item_id not in involved:
            continue
        note_digest = sha256(note.encode()).hexdigest()
        if (item_id, note_digest) in seen or answer_mentions_note(answer, note, names[item_id]):
            continue
        reminders.append({"item_id": item_id, "note_digest": note_digest, "reasons": involved[item_id],
                          "title": title, "note": note})
        if len(reminders) == 2:
            break
    return reminders
