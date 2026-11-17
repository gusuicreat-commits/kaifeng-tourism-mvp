"""Immutable itinerary versions, confirmation receipts and progress events."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0008_itinerary"
down_revision = "0007_vendor_meal_periods"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("trips", sa.Column("progress_version", sa.Integer(), nullable=False, server_default="0"))
    # Each lifecycle action is possible only once; persist its retry key across restarts.
    op.add_column("trips", sa.Column("lifecycle_start_key", sa.Text(), nullable=True))
    op.add_column("trips", sa.Column("lifecycle_finish_key", sa.Text(), nullable=True))
    op.create_check_constraint("ck_trip_progress_version", "trips", "progress_version >= 0")
    op.create_table(
        "itinerary_versions",
        sa.Column("itinerary_version_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("source_candidate_id", sa.Uuid(), sa.ForeignKey("candidate_plans.candidate_id"), nullable=False),
        sa.Column("input_snapshot_id", sa.Uuid(), sa.ForeignKey("planning_input_snapshots.input_snapshot_id"), nullable=False),
        sa.Column("previous_version_id", sa.Uuid(), sa.ForeignKey("itinerary_versions.itinerary_version_id")),
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("fact_refs", postgresql.JSONB(), nullable=False),
        *[sa.Column(name, sa.Text(), nullable=False) for name in ("engine_version", "policy_version", "contract_version")],
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("trip_id", "version_no", name="uq_itinerary_trip_version"),
        sa.CheckConstraint("version_no >= 1", name="ck_itinerary_version_no"),
    )
    op.create_table(
        "confirmation_receipts",
        sa.Column("receipt_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("candidate_id", sa.Uuid(), sa.ForeignKey("candidate_plans.candidate_id"), nullable=False),
        sa.Column("itinerary_version_id", sa.Uuid(), sa.ForeignKey("itinerary_versions.itinerary_version_id"), nullable=False),
        sa.Column("request_fingerprint", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("trip_id", "idempotency_key", name="uq_confirmation_idempotency"),
    )
    op.create_table(
        "progress_events",
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("activity_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("corrects_event_id", sa.Uuid(), sa.ForeignKey("progress_events.event_id")),
        sa.Column("corrected_kind", sa.Text()),
        sa.Column("location", postgresql.JSONB()),
        sa.Column("note", sa.Text()),
        sa.Column("provenance", postgresql.JSONB(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")),
        sa.UniqueConstraint("trip_id", "idempotency_key", name="uq_progress_idempotency"),
        sa.CheckConstraint("kind IN ('arrived', 'started', 'completed', 'skipped', 'correction')", name="ck_progress_kind"),
        sa.CheckConstraint(
            "(kind = 'correction' AND corrects_event_id IS NOT NULL AND corrected_kind IS NOT NULL "
            "AND corrected_kind IN ('arrived', 'started', 'completed', 'skipped', 'void')) OR "
            "(kind <> 'correction' AND corrects_event_id IS NULL AND corrected_kind IS NULL)",
            name="ck_progress_correction",
        ),
    )
    indexes = {
        "itinerary_versions": ("trip_id", "source_candidate_id", "input_snapshot_id", "previous_version_id"),
        "confirmation_receipts": ("trip_id", "candidate_id", "itinerary_version_id"),
        "progress_events": ("trip_id", "corrects_event_id"),
    }
    for table, columns in indexes.items():
        for column in columns:
            op.create_index(f"ix_{table}_{column}", table, [column])
        op.execute(f"""CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table}
                       FOR EACH ROW EXECUTE FUNCTION reject_trip_record_mutation()""")
    op.create_foreign_key("fk_trips_current_itinerary", "trips", "itinerary_versions",
                          ["current_itinerary_version_id"], ["itinerary_version_id"])
    op.create_index("ix_trips_current_itinerary_version_id", "trips", ["current_itinerary_version_id"])


def downgrade():
    op.drop_index("ix_trips_current_itinerary_version_id", "trips")
    op.drop_constraint("fk_trips_current_itinerary", "trips", type_="foreignkey")
    op.drop_table("progress_events")
    op.drop_table("confirmation_receipts")
    op.drop_table("itinerary_versions")
    op.drop_constraint("ck_trip_progress_version", "trips", type_="check")
    for column in ("lifecycle_finish_key", "lifecycle_start_key", "progress_version"):
        op.drop_column("trips", column)
