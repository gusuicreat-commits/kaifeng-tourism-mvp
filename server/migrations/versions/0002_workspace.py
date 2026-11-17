"""Travel workspace, basket revisions and immutable interest snapshots."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_workspace"
down_revision = "0001_content"
branch_labels = None
depends_on = None


def timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "trips",
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("owner_ref", sa.Text(), nullable=False),
        sa.Column("city", sa.Text(), server_default="kaifeng", nullable=False),
        sa.Column("lifecycle", sa.Text(), server_default="draft", nullable=False),
        sa.Column("basket_revision", sa.Integer(), server_default="0", nullable=False),
        sa.Column("current_interest_snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("current_itinerary_version_id", sa.Uuid(), nullable=True),
        *timestamps(),
        sa.PrimaryKeyConstraint("trip_id"),
        sa.CheckConstraint("lifecycle IN ('draft', 'confirmed', 'in_progress', 'finished')", name="ck_trip_lifecycle"),
        sa.CheckConstraint("basket_revision >= 0", name="ck_trip_basket_revision"),
    )
    op.create_index("ix_trips_owner_ref", "trips", ["owner_ref"])
    op.create_index("ix_trips_current_interest_snapshot_id", "trips", ["current_interest_snapshot_id"])
    op.create_table(
        "basket_items",
        sa.Column("basket_item_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("item_id", sa.Text(), nullable=False),
        sa.Column("interest_group", sa.Text(), nullable=False),
        sa.Column("priority", sa.Text(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("expression", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("added_revision", sa.Integer(), nullable=False),
        sa.Column("updated_revision", sa.Integer(), nullable=False),
        sa.Column("removed_revision", sa.Integer(), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        *timestamps(),
        sa.PrimaryKeyConstraint("basket_item_id"),
        sa.ForeignKeyConstraint(["trip_id"], ["trips.trip_id"]),
        sa.ForeignKeyConstraint(["item_id"], ["catalog_items.item_id"]),
        sa.CheckConstraint("interest_group IN ('play', 'eat')", name="ck_basket_interest_group"),
        sa.CheckConstraint("priority IN ('must', 'want', 'backup')", name="ck_basket_priority"),
        sa.CheckConstraint("rank IS NULL OR rank >= 1", name="ck_basket_rank"),
        sa.CheckConstraint("added_revision >= 1 AND updated_revision >= added_revision", name="ck_basket_revisions"),
        sa.CheckConstraint(
            "(removed_at IS NULL AND removed_revision IS NULL) OR "
            "(removed_at IS NOT NULL AND removed_revision IS NOT NULL AND removed_revision >= updated_revision)",
            name="ck_basket_removal",
        ),
    )
    op.create_index("ix_basket_items_item_id", "basket_items", ["item_id"])
    op.create_index(
        "uq_basket_active_item", "basket_items", ["trip_id", "item_id"], unique=True,
        postgresql_where=sa.text("removed_at IS NULL"),
    )
    op.create_table(
        "interest_snapshots",
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("basket_revision", sa.Integer(), nullable=False),
        sa.Column("entries", postgresql.JSONB(), nullable=False),
        sa.Column("participating_groups", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("snapshot_id"),
        sa.ForeignKeyConstraint(["trip_id"], ["trips.trip_id"]),
        sa.UniqueConstraint("trip_id", "basket_revision", name="uq_interest_snapshot_revision"),
        sa.CheckConstraint("basket_revision >= 0", name="ck_snapshot_basket_revision"),
    )
    op.create_foreign_key(
        "fk_trips_current_interest_snapshot", "trips", "interest_snapshots",
        ["current_interest_snapshot_id"], ["snapshot_id"],
    )
    op.execute("""
        CREATE FUNCTION reject_interest_snapshot_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'interest_snapshots are immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER interest_snapshots_immutable
        BEFORE UPDATE OR DELETE ON interest_snapshots
        FOR EACH ROW EXECUTE FUNCTION reject_interest_snapshot_mutation()
    """)
    op.create_table(
        "fact_gaps",
        sa.Column("gap_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("job_ref", sa.Text(), nullable=True),
        sa.Column("input_ref", sa.Text(), nullable=True),
        sa.Column("object_type", sa.Text(), nullable=False),
        sa.Column("object_id", sa.Text(), nullable=False),
        sa.Column("target_date", sa.Date(), nullable=True),
        sa.Column("field", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("requirement", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="open", nullable=False),
        sa.Column("resolution", postgresql.JSONB(none_as_null=True), nullable=True),
        *timestamps(),
        sa.PrimaryKeyConstraint("gap_id"),
        sa.ForeignKeyConstraint(["trip_id"], ["trips.trip_id"]),
        sa.CheckConstraint("requirement IN ('blocking', 'advisory')", name="ck_fact_gap_requirement"),
        sa.CheckConstraint("status IN ('open', 'resolved', 'not_applicable')", name="ck_fact_gap_status"),
    )
    op.create_index("ix_fact_gaps_trip_status", "fact_gaps", ["trip_id", "status"])


def downgrade() -> None:
    op.drop_table("fact_gaps")
    op.drop_constraint("fk_trips_current_interest_snapshot", "trips", type_="foreignkey")
    op.drop_table("interest_snapshots")
    op.execute("DROP FUNCTION reject_interest_snapshot_mutation()")
    op.drop_table("basket_items")
    op.drop_table("trips")
