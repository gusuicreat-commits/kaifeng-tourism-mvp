"""Conversation replanning and snapshot-bound coverage exceptions."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013_scoped_replan"
down_revision = "0012_replan"
branch_labels = None
depends_on = None

OLD_KINDS = "'add_interest', 'change_priority', 'adopt_backup', 'remove_interest', 'relax_requirement', 'conflict_adjustment'"


def upgrade():
    op.create_table(
        "coverage_exceptions",
        sa.Column("exception_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("group", sa.Text(), nullable=False),
        sa.Column("interest_snapshot_id", sa.Uuid(), sa.ForeignKey("interest_snapshots.snapshot_id"), nullable=False),
        sa.Column("source_job_id", sa.Uuid(), sa.ForeignKey("planning_jobs.job_id"), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("provenance", JSONB(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.CheckConstraint("\"group\" IN ('play', 'eat')", name="ck_coverage_exception_group"),
        sa.CheckConstraint("status IN ('active', 'void')", name="ck_coverage_exception_status"),
        sa.UniqueConstraint("trip_id", "idempotency_key", name="uq_coverage_exception_key"),
    )
    for name in ("trip_id", "interest_snapshot_id", "source_job_id"):
        op.create_index(f"ix_coverage_exceptions_{name}", "coverage_exceptions", [name])
    for table in ("trips", "planning_input_snapshots"):
        op.add_column(table, sa.Column("coverage_revision", sa.Integer(), nullable=False, server_default="0"))
        op.create_check_constraint(f"ck_{table}_coverage_revision", table, "coverage_revision >= 0")
    op.drop_constraint("ck_proposal_kind", "change_proposals")
    op.create_check_constraint("ck_proposal_kind", "change_proposals", f"kind IN ({OLD_KINDS}, 'coverage_exception')")


def downgrade():
    op.execute("DELETE FROM change_proposals WHERE kind = 'coverage_exception'")
    op.drop_constraint("ck_proposal_kind", "change_proposals")
    op.create_check_constraint("ck_proposal_kind", "change_proposals", f"kind IN ({OLD_KINDS})")
    for table in ("planning_input_snapshots", "trips"):
        op.drop_constraint(f"ck_{table}_coverage_revision", table)
        op.drop_column(table, "coverage_revision")
    op.drop_table("coverage_exceptions")
