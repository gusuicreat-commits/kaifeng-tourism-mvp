from datetime import date, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from bianliang.content import models as m
from bianliang.jobs import schemas as job_schemas, service as jobs
from bianliang.jobs.handlers import HandlerRegistry
from bianliang.jobs.worker import Worker
from bianliang.planner.solver import solve
from bianliang.planning.facts import TABLES, load_facts
from bianliang.planning.handler import make_handler
from bianliang.planning.prepare import prepare
from bianliang.planning.transfers import FixtureTransferProvider
from bianliang.requirements import schemas as requirement_schemas, service as requirements
from bianliang.requirements.fields import FIELD_REGISTRY
from bianliang.workspace import schemas as workspace_schemas, service as workspace
from tests.s3_helpers import change
from tests.test_workspace import OWNER

DAY = date(2026, 11, 17)
ZONE = ZoneInfo("Asia/Shanghai")
COMMON = {"planning_status": "reference", "validation_status": "unverified", "rights_status": "internal_only",
          "business_status": "active", "planning_note": "synthetic S5 test fixture"}


def at(clock, day=DAY):
    return datetime.fromisoformat(f"{day.isoformat()}T{clock}:00").replace(tzinfo=ZONE)


class PlanningCatalog:
    def __init__(self, session):
        self.session = session

    def add(self, model, **values):
        row = model(**COMMON, **values)
        self.session.add(row)
        self.session.flush()
        if model is not m.Source:
            if self.session.get(m.Source, "planning-fixture") is None:
                self.session.add(m.Source(source_id="planning-fixture", name="Synthetic planning source", source_type="fixture", **COMMON))
                self.session.flush()
            kind = next(kind for kind, (table, _) in TABLES.items() if table is model)
            object_id = str(getattr(row, next(iter(model.__table__.primary_key.columns)).key))
            self.session.add(m.FactEvidence(object_type=kind, object_id=object_id, source_id="planning-fixture"))
            self.session.flush()
        return row

    def place(self, identity, kind="scenic", parent=None, *, catalog=True):
        row = self.add(m.Place, place_id=identity, name=identity, place_type=kind, parent_place_id=parent)
        if catalog:
            self.session.add(m.CatalogItem(item_id=f"place:{identity}", item_type="place", place_id=identity, title=identity))
            self.session.flush()
        return row

    def opening(self, place_id, start="08:00", end="20:00", *, day=DAY, last=None, identity=None):
        return self.add(m.OpeningRule, rule_id=identity or f"open:{place_id}:{day}", place_id=place_id,
                        business_date=day, opens_at=at(start, day), closes_at=at(end, day),
                        last_entry_at=at(last, day) if last else None)

    def program(self, identity, place_id="stage1", start="10:00", end="10:30", *, day=DAY):
        row = self.add(m.Program, program_id=identity, name=identity, place_id=place_id)
        self.session.add(m.CatalogItem(item_id=f"program:{identity}", item_type="program", program_id=identity, title=identity))
        self.session.flush()
        self.show_session(identity, start, end, day=day, stage=place_id)
        return row

    def show_session(self, program, start, end, *, day=DAY, stage="stage1", identity=None):
        return self.add(m.ShowSession, session_id=identity or f"show:{program}:{day}:{start}", program_id=program,
                        business_date=day, starts_at=at(start, day), ends_at=at(end, day) if end else None, stage_place_id=stage)

    def vendor(self, identity, place_id, *, spicy="none", meals=None):
        row = self.add(m.Vendor, vendor_id=identity, place_id=place_id, spiciness=spicy,
                       meal_periods=["lunch", "dinner"] if meals is None else meals)
        self.session.add(m.CatalogItem(item_id=f"vendor:{identity}", item_type="vendor", vendor_id=identity, title=identity))
        self.session.flush()
        return row

    def food(self, identity, vendors):
        row = self.add(m.Food, food_id=identity, name=identity)
        self.session.add(m.CatalogItem(item_id=f"food:{identity}", item_type="food", food_id=identity, title=identity))
        self.session.flush()
        for vendor in vendors:
            self.add(m.FoodSupply, supply_id=f"supply:{identity}:{vendor}", food_id=identity, vendor_id=vendor,
                     evidence_note="synthetic supplier evidence")
        return row

    def seed(self):
        for identity in ("park", "otherpark", "start", "end"):
            self.place(identity)
            self.opening(identity)
        for identity in ("restaurant1", "restaurant2"):
            self.place(identity, "restaurant", catalog=False)
        self.place("stage1", "stage", "park", catalog=False)
        self.place("stage2", "stage", "park", catalog=False)
        self.opening("restaurant1")
        self.opening("restaurant2")
        self.program("show1", "stage1", "10:00", "10:30")
        self.program("show2", "stage2", "11:00", "11:30")
        self.vendor("vendor1", "restaurant1")
        self.vendor("vendor2", "restaurant2")
        self.food("cake", ["vendor1", "vendor2"])
        self.food("food_wb_000001", ["vendor1"])
        self.food("food_wb_000002", ["vendor2"])
        return self


def document(**overrides):
    values = {
        "dates": {"start_date": str(DAY), "end_date": str(DAY)},
        "day_windows": {"default": {"start": "09:00", "end": "18:00"}, "overrides": {}},
        "start_point": {"place_id": "start", "label": "Start", "coordinate_system": "unknown"},
        "end_point": {"place_id": "end", "label": "End", "coordinate_system": "unknown"},
        "party": {"size": 2, "breakdown": None}, "transport_modes": ["walk"],
        "visit_durations": {"place:park": {"minutes": 180}, "place:otherpark": {"minutes": 60},
                            "vendor:vendor1": {"minutes": 45}, "vendor:vendor2": {"minutes": 45}, "food:cake": {"minutes": 45}},
        "pace": "balanced", "play_eat_focus": "balanced",
    }
    values.update(overrides)
    result = {name: {"state": "unset", "value": None, "strength": None} for name in FIELD_REGISTRY}
    for name, val in values.items():
        if isinstance(val, dict) and "state" in val:
            result[name] = val
        else:
            result[name] = {"state": "value", "value": val, "strength": None}
    for name in ("meal_authorizations", "budget"):
        if name not in overrides:
            result[name] = {"state": "unlimited", "value": None, "strength": None}
    return result


def lunch(*, substitute=None, window=None, stay=45):
    return {"meals": [{"date": str(DAY), "meal": "lunch", "window": window or {"start": "12:00", "end": "14:00"}, "stay_min": stay}],
            "snack_substitutions": [{"date": str(DAY), "meal": "lunch", "item_id": substitute}] if substitute else []}


def entries(session, selections):
    result = []
    for selection in selections:
        identity, priority, *rank = selection
        item = session.get(m.CatalogItem, identity)
        result.append({"item_id": identity, "item_type": item.item_type, "title": item.title,
                       "interest_group": "play" if item.item_type in ("place", "program") else "eat",
                       "priority": priority, "rank": rank[0] if rank else None, "expression": {}})
    return result


def prepared(session, selections, doc=None, provider=None):
    selected = entries(session, selections)
    groups = [group for group in ("play", "eat") if any(e["interest_group"] == group and e["priority"] != "backup" for e in selected)]
    return prepare(str(uuid4()), selected, doc or document(), groups, DAY, load_facts(session),
                   provider if provider is not None else FixtureTransferProvider(default_minutes=5))


def enqueue(session, selections, doc=None, *, trip_id=None, key=None):
    owner = OWNER["X-BL-Owner"]
    trip = workspace.create_trip(session, owner, "kaifeng") if trip_id is None else workspace.get_trip(session, trip_id, owner)
    if trip_id is None:
        for identity, priority, *rank in selections:
            workspace.put_item(session, trip.trip_id, owner, identity, workspace_schemas.BasketItemWrite(
                expected_revision=trip.basket_revision, priority=priority, rank=rank[0] if rank else None))
        workspace.confirm_interests(session, trip.trip_id, owner, trip.basket_revision)
    if doc is not None or trip.requirement_revision == 0:
        changes = [change(name, condition.get("value"), state=condition["state"], strength=condition.get("strength"))
                   for name, condition in (doc or document()).items() if condition["state"] != "unset"]
        requirements.patch_requirements(session, trip.trip_id, owner, requirement_schemas.PatchRequirements(
            expected_revision=trip.requirement_revision, changes=changes))
    job, _ = jobs.create_job(session, trip.trip_id, owner, job_schemas.CreateJob(kind="initial", idempotency_key=key or uuid4().hex))
    return job


def worker(sessions, *, provider=None, engine=solve, **kwargs):
    handlers = HandlerRegistry()
    handlers.register("plan", make_handler(provider=provider if provider is not None else FixtureTransferProvider(default_minutes=5), engine=engine))
    return Worker(sessions, handlers=handlers, **kwargs)
