"""Preserve unmapped legacy vendor meal periods."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0007_vendor_meal_periods"
down_revision = "0006_provider_snapshots"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("vendors", sa.Column("meal_periods_raw", postgresql.ARRAY(sa.Text()),
                                     nullable=False, server_default="{}"))


def downgrade():
    op.drop_column("vendors", "meal_periods_raw")
