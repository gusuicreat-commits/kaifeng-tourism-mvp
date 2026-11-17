"""Persistent jobs, immutable planning inputs and append-only status events."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0004_jobs"
down_revision = "0003_requirements_expenses"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "planning_input_snapshots",
        sa.Column("input_snapshot_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("interest_snapshot_id", sa.Uuid(), sa.ForeignKey("interest_snapshots.snapshot_id"), nullable=False),
        sa.Column("requirement_revision_no", sa.Integer(), nullable=False),
        sa.Column("requirement_document", postgresql.JSONB(), nullable=False),
        sa.Column("expense_revision", sa.Integer(), nullable=False),
        sa.Column("base_itinerary_version_id", sa.Uuid(), nullable=True),
        sa.Column("progress_version", sa.Integer(), nullable=True),
        sa.Column("fact_snapshot", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("requirement_revision_no >= 0 AND expense_revision >= 0", name="ck_planning_input_revisions"),
        sa.CheckConstraint("jsonb_typeof(fact_snapshot) = 'object'", name="ck_planning_fact_snapshot"),
    )
    for column in ("trip_id", "interest_snapshot_id"):
        op.create_index(f"ix_planning_input_snapshots_{column}", "planning_input_snapshots", [column])
    op.create_table(
        "planning_jobs",
        sa.Column("job_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("input_snapshot_id", sa.Uuid(), sa.ForeignKey("planning_input_snapshots.input_snapshot_id"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("scope", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("objective", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("business_result", sa.Text(), nullable=True),
        sa.Column("result_ref", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("error", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidated_reason", sa.Text(), nullable=True),
        sa.Column("retry_of_job_id", sa.Uuid(), sa.ForeignKey("planning_jobs.job_id"), nullable=True),
        sa.Column("attempt", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False),
        sa.Column("lease_owner", sa.Text(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("not_before", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('initial', 'alternative', 'replan', 'resume_after_facts')", name="ck_planning_job_kind"),
        sa.CheckConstraint(
            "status IN ('queued', 'preparing', 'solving', 'reviewing', 'succeeded', 'failed', 'cancelled', 'invalidated')",
            name="ck_planning_job_status",
        ),
        sa.CheckConstraint(
            "business_result IS NULL OR (status = 'succeeded' AND business_result IN "
            "('need_user_info', 'need_facts', 'proven_conflict', 'not_found_yet', 'feasible'))",
            name="ck_planning_job_business_result",
        ),
        sa.CheckConstraint("result_ref IS NULL OR status = 'succeeded'", name="ck_planning_job_result_ref"),
        sa.CheckConstraint("attempt >= 0 AND max_attempts >= 1", name="ck_planning_job_attempts"),
    )
    for column in ("input_snapshot_id", "retry_of_job_id"):
        op.create_index(f"ix_planning_jobs_{column}", "planning_jobs", [column])
    op.create_index("uq_planning_jobs_idempotency", "planning_jobs", ["trip_id", "idempotency_key"],
                    unique=True, postgresql_where=sa.text("idempotency_key IS NOT NULL"))
    op.create_index("ix_planning_jobs_status_lease", "planning_jobs", ["status", "lease_expires_at"])
    op.create_table(
        "job_events",
        sa.Column("event_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("planning_jobs.job_id"), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("from_status", sa.Text(), nullable=True),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("detail", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
    )
    op.create_index("ix_job_events_job_id", "job_events", ["job_id"])
    op.execute("""
        CREATE FUNCTION guard_planning_input_snapshot() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF OLD.fact_snapshot = '{}'::jsonb AND NEW.fact_snapshot <> '{}'::jsonb
                   AND jsonb_typeof(NEW.fact_snapshot) = 'object'
                   AND (to_jsonb(OLD) - 'fact_snapshot') = (to_jsonb(NEW) - 'fact_snapshot') THEN
                    RETURN NEW;
                END IF;
            END IF;
            RAISE EXCEPTION 'planning_input_snapshots are immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER planning_input_snapshots_immutable BEFORE UPDATE OR DELETE ON planning_input_snapshots
        FOR EACH ROW EXECUTE FUNCTION guard_planning_input_snapshot()
    """)
    op.execute("""
        CREATE TRIGGER job_events_immutable BEFORE UPDATE OR DELETE ON job_events
        FOR EACH ROW EXECUTE FUNCTION reject_trip_record_mutation()
    """)


def downgrade() -> None:
    op.drop_table("job_events")
    op.drop_table("planning_jobs")
    op.drop_table("planning_input_snapshots")
    op.execute("DROP FUNCTION guard_planning_input_snapshot()")
