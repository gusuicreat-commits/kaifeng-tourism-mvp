from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0027_basket_item_source"
down_revision = "0025_private_purge"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("basket_items", sa.Column("source", sa.Text(), server_default="user", nullable=False))
    op.create_check_constraint("ck_basket_source", "basket_items", "source IN ('user', 'assistant_recommended')")
    op.create_table(
        "arrange_receipts",
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("card_id", sa.String(90), primary_key=True),
        sa.Column("submission_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("planning_jobs.job_id", ondelete="CASCADE"), nullable=False),
        sa.Column("added_items", JSONB, nullable=False),
        sa.Column("requirement_revision", sa.Integer(), nullable=False),
    )
    op.create_index("ix_arrange_receipts_trip_id", "arrange_receipts", ["trip_id"])
    op.create_index("ix_arrange_receipts_job_id", "arrange_receipts", ["job_id"])


def downgrade():
    op.drop_table("arrange_receipts")
    op.drop_constraint("ck_basket_source", "basket_items", type_="check")
    op.drop_column("basket_items", "source")
