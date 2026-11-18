import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0017_visit_durations"
down_revision = "0016_regular_opening_rules"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("places", sa.Column("suggested_stay_range", JSONB(), nullable=True))
    op.create_table(
        "visit_duration_cache",
        sa.Column("cache_key", sa.Text(), primary_key=True),
        sa.Column("estimate", JSONB(), nullable=False),
    )


def downgrade():
    op.drop_table("visit_duration_cache")
    op.drop_column("places", "suggested_stay_range")
