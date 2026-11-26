"""Store independently confirmable candidates for one planning job."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0022_candidate_variants"
down_revision = "0021_regular_segments"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("candidate_plans", sa.Column("variant", sa.Text(), nullable=False, server_default="default"))
    for column in ("tradeoff_options", "transfer_overrides"):
        op.add_column("candidate_plans", sa.Column(column, postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))
        op.create_check_constraint(f"ck_candidate_{column}_array", "candidate_plans", f"jsonb_typeof({column}) = 'array'")
    op.create_unique_constraint("uq_candidate_job_variant", "candidate_plans", ["job_id", "variant"])
    op.drop_index("ix_candidate_plans_job_id", table_name="candidate_plans")
    op.create_index("ix_candidate_plans_job_id", "candidate_plans", ["job_id"])


def downgrade():
    # Hold the lock through the new index so that a concurrent insert cannot race the check.
    op.execute("LOCK TABLE candidate_plans IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM candidate_plans GROUP BY job_id HAVING count(*) > 1) THEN
                RAISE EXCEPTION 'cannot downgrade candidate variants: a planning job has multiple candidates';
            END IF;
            IF EXISTS (SELECT 1 FROM candidate_plans WHERE variant <> 'default'
                        OR tradeoff_options <> '[]'::jsonb OR transfer_overrides <> '[]'::jsonb) THEN
                RAISE EXCEPTION 'cannot downgrade candidate variants without losing candidate data';
            END IF;
        END $$;
    """)
    op.drop_index("ix_candidate_plans_job_id", table_name="candidate_plans")
    op.create_index("ix_candidate_plans_job_id", "candidate_plans", ["job_id"], unique=True)
    op.drop_constraint("uq_candidate_job_variant", "candidate_plans", type_="unique")
    for column in ("tradeoff_options", "transfer_overrides"):
        op.drop_constraint(f"ck_candidate_{column}_array", "candidate_plans", type_="check")
        op.drop_column("candidate_plans", column)
    op.drop_column("candidate_plans", "variant")
