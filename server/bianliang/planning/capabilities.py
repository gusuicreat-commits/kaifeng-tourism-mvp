from bianliang.jobs.errors import UnsupportedCapability
from bianliang.planner.capabilities import capabilities


def require_capabilities(engine, snapshot, *, trial=False):
    required = {"multi_day" if len(snapshot.get("days", [])) > 1 else "single_day"}
    if snapshot.get("replan"):
        required.add("replan_scope")
    if (snapshot.get("replan") or snapshot.get("commitments") or snapshot.get("rests")
            or any(row.get("fixed_start") is not None for row in snapshot["activities"])):
        required.add("fixed_activities")
    if trial:
        required.add("trial")
    required.update(field for field, condition in snapshot["document"].items()
                    if condition.get("state") == "value" and condition.get("strength") == "hard")
    if snapshot["document"].get("day_assignments", {}).get("state") == "value":
        required.add("day_assignments")
    declaration = getattr(engine, "capabilities", capabilities)
    missing = sorted(required - set(declaration()))
    if missing:
        raise UnsupportedCapability(", ".join(missing))
