"""Append-only external provider results and expiring query cache."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0006_provider_snapshots"
down_revision = "0005_planning"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "provider_snapshots",
        sa.Column("snapshot_id", sa.Uuid(), primary_key=True),
        *[sa.Column(name, sa.Text(), nullable=False) for name in ("provider", "capability", "cache_key", "status")],
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=True),
        sa.Column("error", postgresql.JSONB(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("provider IN ('amap', 'qweather', 'flyai')", name="ck_provider_name"),
        sa.CheckConstraint("(provider = 'amap' AND capability IN ('route', 'poi_search')) OR (provider = 'qweather' AND capability = 'weather_daily') OR (provider = 'flyai' AND capability = 'hotel_search')", name="ck_provider_capability"),
        sa.CheckConstraint("status IN ('ok', 'empty', 'not_configured', 'unavailable', 'timeout', 'rate_limited', 'invalid_response', 'out_of_range', 'upstream_error')", name="ck_provider_status"),
        sa.CheckConstraint("(status = 'ok' AND data IS NOT NULL) OR (status <> 'ok' AND data IS NULL)", name="ck_provider_data"),
    )
    op.create_index("ix_provider_cache", "provider_snapshots", ["provider", "capability", "cache_key", sa.text("fetched_at DESC")])
    op.execute("""
        CREATE TRIGGER provider_snapshots_immutable BEFORE UPDATE OR DELETE ON provider_snapshots
        FOR EACH ROW EXECUTE FUNCTION reject_trip_record_mutation()
    """)


def downgrade():
    op.drop_table("provider_snapshots")
