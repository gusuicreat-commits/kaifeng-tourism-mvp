from bianliang.itinerary.errors import ItineraryError
from bianliang.workspace.service import get_trip

TRANSITIONS = {"start": ("confirmed", "in_progress"), "finish": ("in_progress", "finished")}


def change_lifecycle(session, trip_id, owner, body):
    trip = get_trip(session, trip_id, owner, lock=True)
    source, target = TRANSITIONS[body.action]
    key_field = f"lifecycle_{body.action}_key"
    for action in TRANSITIONS:
        if getattr(trip, f"lifecycle_{action}_key") == body.idempotency_key:
            if action != body.action:
                raise ItineraryError(409, "idempotency_key_reused")
            return {"lifecycle": target}
    if trip.lifecycle != source:
        raise ItineraryError(409, "lifecycle_transition_invalid")
    trip.lifecycle = target
    setattr(trip, key_field, body.idempotency_key)
    session.flush()
    return {"lifecycle": target}
