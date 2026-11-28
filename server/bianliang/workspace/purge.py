import hashlib
import json
from datetime import UTC

from sqlalchemy import delete, func, select, text, update

from bianliang.expenses.models import ExpenseRecord
from bianliang.itinerary.models import ConfirmationReceipt, ItineraryVersion, ProgressEvent
from bianliang.jobs.models import JobEvent, PlanningInputSnapshot, PlanningJob
from bianliang.jobs.state import ACTIVE, transition
from bianliang.planning.models import CandidatePlan, ConflictReport
from bianliang.providers.models import ProviderSnapshot
from bianliang.requirements.models import Question, RequirementRevision
from bianliang.workflow.models import AgentTurn, ChangeProposal, Conversation, Message, WorkflowRun
from bianliang.workflow.state import version_refs
from bianliang.workspace.coverage_models import CoverageException
from bianliang.workspace.lodging_models import OvernightChoice, TripCommitment
from bianliang.workspace.models import BasketItem, FactGap, InterestSnapshot, TravelerNote, Trip


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def count(session, model, condition):
    return session.scalar(select(func.count()).select_from(model).where(condition))


def deletion_preview(session, trip):
    identity = trip.trip_id
    conversations = select(Conversation.conversation_id).where(Conversation.trip_id == identity)
    counts = {name: count(session, model, model.trip_id == identity) for name, model in (
        ('route_count', ItineraryVersion), ('candidate_count', CandidatePlan), ('expense_count', ExpenseRecord),
        ('progress_count', ProgressEvent), ('private_query_count', ProviderSnapshot), ('job_count', PlanningJob),
        ('traveler_note_count', TravelerNote),
    )}
    counts['message_count'] = count(session, Message, Message.conversation_id.in_(conversations))
    counts['personal_point_count'] = session.scalar(text('''SELECT count(*) FROM (
        SELECT document->field->'value' AS point FROM requirement_revisions,
          unnest(ARRAY['start_point','end_point']) AS field
          WHERE trip_id=:trip AND document->field->>'state'='value'
        UNION SELECT place FROM overnight_choices WHERE trip_id=:trip
    ) points WHERE jsonb_typeof(point)='object' '''), {'trip': identity})
    version = fingerprint([str(identity), version_refs(trip), trip.updated_at.astimezone(UTC).isoformat(), counts])
    return {'trip_id': identity, 'lifecycle': trip.lifecycle, 'expected_version': version, **counts}


def purge_conversations(session, conversations):
    runs = select(WorkflowRun.run_id).where(WorkflowRun.conversation_id.in_(conversations))
    messages = Message.conversation_id.in_(conversations)
    session.execute(update(Message).where(messages, Message.turn_id.is_not(None)).values(turn_id=None))
    session.execute(delete(AgentTurn).where(AgentTurn.run_id.in_(runs)))
    session.execute(delete(Message).where(messages))
    session.execute(delete(WorkflowRun).where(WorkflowRun.conversation_id.in_(conversations)))
    session.execute(delete(Conversation).where(Conversation.conversation_id.in_(conversations)))


def purge_trip(session, trip):
    identity = trip.trip_id
    jobs = select(PlanningJob).where(PlanningJob.trip_id == identity).order_by(PlanningJob.job_id).with_for_update()
    for job in session.scalars(jobs.execution_options(populate_existing=True)):
        if job.status in ACTIVE:
            transition(job, 'cancelled', reason='trip_deleted')
    trip.current_itinerary_version_id = trip.current_interest_snapshot_id = None
    session.flush()
    session.execute(text("SELECT set_config('bianliang.purge_trip', pg_current_xact_id()::text || '/' || :trip, true)"), {'trip': str(identity)})
    for model in (TravelerNote, Question, ChangeProposal, ConfirmationReceipt, ProgressEvent, OvernightChoice, TripCommitment,
                  CoverageException, FactGap, ExpenseRecord, ItineraryVersion, CandidatePlan, ConflictReport):
        session.execute(delete(model).where(model.trip_id == identity))
    purge_conversations(session, select(Conversation.conversation_id).where(Conversation.trip_id == identity))
    session.execute(delete(JobEvent).where(JobEvent.job_id.in_(select(PlanningJob.job_id).where(PlanningJob.trip_id == identity))))
    for model in (PlanningJob, PlanningInputSnapshot, InterestSnapshot, RequirementRevision, BasketItem, ProviderSnapshot):
        session.execute(delete(model).where(model.trip_id == identity))
    session.execute(delete(Trip).where(Trip.trip_id == identity))
    session.execute(text("SELECT set_config('bianliang.purge_trip', '', true)"))


def purge_owner_data(session, owner):
    trips = select(Trip).where(Trip.owner_ref == owner).order_by(Trip.trip_id).with_for_update()
    for trip in session.scalars(trips):
        purge_trip(session, trip)
    unattached = select(Conversation.conversation_id).where(Conversation.owner_ref == owner, Conversation.trip_id.is_(None))
    for identity in session.scalars(unattached.with_for_update()):
        session.execute(text("SELECT set_config('bianliang.purge_conversation', pg_current_xact_id()::text || '/' || :id, true)"), {'id': str(identity)})
        purge_conversations(session, [identity])
    session.execute(text("SELECT set_config('bianliang.purge_conversation', '', true)"))
