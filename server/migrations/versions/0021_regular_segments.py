import sqlalchemy as sa
from alembic import op


revision = "0021_regular_segments"
down_revision = "0020_planning_job_progress"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("regular_opening_rules", sa.Column("segment", sa.Integer(), nullable=False, server_default="1"))
    op.create_check_constraint("ck_regular_segment_positive", "regular_opening_rules", "segment >= 1")


def downgrade():
    op.drop_constraint("ck_regular_segment_positive", "regular_opening_rules", type_="check")
    op.drop_column("regular_opening_rules", "segment")
