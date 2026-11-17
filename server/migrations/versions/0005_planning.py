"""Immutable single-day candidates and conflict evidence."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0005_planning"
down_revision = "0004_jobs"
branch_labels = None
depends_on = None


def references():
    return [
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("planning_jobs.job_id"), nullable=False),
        sa.Column("input_snapshot_id", sa.Uuid(), sa.ForeignKey("planning_input_snapshots.input_snapshot_id"), nullable=False),
    ]


def upgrade():
    op.create_table(
        "candidate_plans", sa.Column("candidate_id", sa.Uuid(), primary_key=True), *references(),
        sa.Column("status", sa.Text(), nullable=False),
        *[sa.Column(name, postgresql.JSONB(), nullable=False) for name in
          ("day", "interest_outcomes", "coverage", "meals", "costs", "assumptions", "review")],
        *[sa.Column(name, sa.Text(), nullable=False) for name in
          ("engine_version", "policy_version", "contract_version", "stop_reason")],
        sa.Column("solve_seconds", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('draft', 'confirmable', 'confirmed', 'invalidated', 'superseded')", name="ck_candidate_status"),
        sa.CheckConstraint("solve_seconds >= 0", name="ck_candidate_solve_seconds"),
    )
    op.create_table(
        "conflict_reports", sa.Column("report_id", sa.Uuid(), primary_key=True), *references(),
        *[sa.Column(name, postgresql.JSONB(), nullable=False) for name in
          ("involved", "constraints", "explanation_facts", "missing")],
        *[sa.Column(name, sa.Text(), nullable=False) for name in
          ("scope", "completeness", "engine_version", "policy_version")],
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    for table in ("candidate_plans", "conflict_reports"):
        for column in ("trip_id", "job_id", "input_snapshot_id"):
            op.create_index(f"ix_{table}_{column}", table, [column], unique=column == "job_id")
    op.execute("""
        CREATE FUNCTION guard_candidate_plan() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF (to_jsonb(OLD) - 'status') = (to_jsonb(NEW) - 'status') THEN RETURN NEW; END IF;
            END IF;
            RAISE EXCEPTION 'candidate content is immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER candidate_plans_immutable BEFORE UPDATE OR DELETE ON candidate_plans
        FOR EACH ROW EXECUTE FUNCTION guard_candidate_plan()
    """)
    op.execute("""
        CREATE TRIGGER conflict_reports_immutable BEFORE UPDATE OR DELETE ON conflict_reports
        FOR EACH ROW EXECUTE FUNCTION reject_trip_record_mutation()
    """)


def downgrade():
    op.drop_table("conflict_reports")
    op.drop_table("candidate_plans")
    op.execute("DROP FUNCTION guard_candidate_plan()")
