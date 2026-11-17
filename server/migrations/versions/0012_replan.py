"""Scoped replanning and isolated conflict trials."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012_replan"
down_revision = "0011_multiday"
branch_labels = None
depends_on = None

OLD_KINDS = "'add_interest', 'change_priority', 'adopt_backup', 'remove_interest', 'relax_requirement'"
JOB_KINDS = "'initial', 'alternative', 'replan', 'resume_after_facts'"


def upgrade():
    for table, name in (("trips", "replan_scope"), ("planning_input_snapshots", "replan_scope"),
                        ("planning_input_snapshots", "context"), ("candidate_plans", "diff")):
        op.add_column(table, sa.Column(name, JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.drop_constraint("ck_planning_job_kind", "planning_jobs")
    op.create_check_constraint("ck_planning_job_kind", "planning_jobs", f"kind IN ({JOB_KINDS}, 'trial')")
    op.drop_constraint("ck_proposal_kind", "change_proposals")
    op.create_check_constraint("ck_proposal_kind", "change_proposals", f"kind IN ({OLD_KINDS}, 'conflict_adjustment')")
    op.alter_column("change_proposals", "source_turn_id", existing_type=sa.Uuid(), nullable=True)
    for name, target in (("conflict_report_id", "conflict_reports.report_id"),
                         ("trial_job_id", "planning_jobs.job_id"), ("trial_candidate_id", "candidate_plans.candidate_id")):
        op.add_column("change_proposals", sa.Column(name, sa.Uuid(), sa.ForeignKey(target, name=f"fk_proposal_{name}")))
        op.create_index(f"ix_change_proposals_{name}", "change_proposals", [name])
    op.add_column("change_proposals", sa.Column("validation_status", sa.Text(), nullable=False, server_default="unverified"))
    op.add_column("change_proposals", sa.Column("trial_result", JSONB()))
    op.create_check_constraint("ck_proposal_validation", "change_proposals",
        "validation_status IN ('unverified', 'direction_only', 'verified_feasible', 'still_conflict', "
        "'needs_facts', 'needs_user_info', 'not_found_yet')")


def downgrade():
    op.execute("DELETE FROM change_proposals WHERE kind = 'conflict_adjustment'")
    op.drop_constraint("ck_proposal_validation", "change_proposals")
    for name in ("trial_result", "validation_status", "trial_candidate_id", "trial_job_id", "conflict_report_id"):
        op.drop_column("change_proposals", name)
    op.alter_column("change_proposals", "source_turn_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_constraint("ck_proposal_kind", "change_proposals")
    op.create_check_constraint("ck_proposal_kind", "change_proposals", f"kind IN ({OLD_KINDS})")
    op.drop_constraint("ck_planning_job_kind", "planning_jobs")
    # Retain immutable trial history when rolling the schema back.
    op.execute("UPDATE planning_jobs SET kind = 'alternative' WHERE kind = 'trial'")
    op.create_check_constraint("ck_planning_job_kind", "planning_jobs", f"kind IN ({JOB_KINDS})")
    for table, name in (("candidate_plans", "diff"), ("planning_input_snapshots", "context"),
                        ("planning_input_snapshots", "replan_scope"), ("trips", "replan_scope")):
        op.drop_column(table, name)
