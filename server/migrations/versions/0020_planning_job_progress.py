import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision = "0020_planning_job_progress"
down_revision = "0019_ticket_validity_days"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("planning_jobs", sa.Column("progress", JSONB(), nullable=True))


def downgrade():
    op.drop_column("planning_jobs", "progress")
