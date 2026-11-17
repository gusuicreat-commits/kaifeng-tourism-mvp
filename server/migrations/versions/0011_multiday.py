"""Multiday lodging, commitments and frozen planning revisions."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0011_multiday"
down_revision = "0009_assistant"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("trips", "planning_input_snapshots"):
        op.add_column(table, sa.Column("lodging_revision", sa.Integer(), nullable=False, server_default="0"))
        op.create_check_constraint(f"ck_{table}_lodging_revision", table, "lodging_revision >= 0")
    op.add_column("planning_input_snapshots", sa.Column("lodging_snapshot", postgresql.JSONB(), nullable=False,
                                                       server_default=sa.text("'{}'::jsonb")))
    for name in ("days", "weather"):
        op.add_column("candidate_plans", sa.Column(name, postgresql.JSONB(), nullable=False,
                                                  server_default=sa.text("'[]'::jsonb")))
    op.create_table(
        "overnight_choices",
        sa.Column("choice_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("night_date", sa.Date(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("place", postgresql.JSONB(), nullable=False),
        sa.Column("provider_snapshot_id", sa.Uuid(), sa.ForeignKey("provider_snapshots.snapshot_id")),
        sa.Column("quote", postgresql.JSONB(), nullable=False),
        sa.Column("booked", sa.Boolean(), nullable=False),
        sa.Column("check_in_time", sa.Time()), sa.Column("check_out_time", sa.Time()),
        sa.Column("provenance", postgresql.JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("trip_id", "night_date", name="uq_overnight_trip_night"),
        sa.CheckConstraint("kind IN ('hotel_candidate', 'user_booked', 'custom_location')", name="ck_overnight_kind"),
        sa.CheckConstraint("booked = (kind = 'user_booked')", name="ck_overnight_booked"),
        sa.CheckConstraint("revision >= 1", name="ck_overnight_revision"),
    )
    op.create_table(
        "trip_commitments",
        sa.Column("commitment_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("item_id", sa.Text(), sa.ForeignKey("catalog_items.item_id"), nullable=False),
        sa.Column("session_id", sa.Text(), sa.ForeignKey("show_sessions.session_id")),
        sa.Column("ticket_product_id", sa.Text(), sa.ForeignKey("ticket_products.ticket_product_id")),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("provenance", postgresql.JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("kind IN ('booked_session', 'held_ticket', 'booked_activity')", name="ck_commitment_kind"),
        sa.CheckConstraint("revision >= 1", name="ck_commitment_revision"),
    )
    for table, columns in (("overnight_choices", ("trip_id", "provider_snapshot_id")),
                           ("trip_commitments", ("trip_id", "item_id", "session_id", "ticket_product_id"))):
        for column in columns:
            op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade():
    op.drop_table("trip_commitments")
    op.drop_table("overnight_choices")
    for name in ("days", "weather"):
        op.drop_column("candidate_plans", name)
    op.drop_column("planning_input_snapshots", "lodging_snapshot")
    for table in ("planning_input_snapshots", "trips"):
        op.drop_constraint(f"ck_{table}_lodging_revision", table, type_="check")
        op.drop_column(table, "lodging_revision")
