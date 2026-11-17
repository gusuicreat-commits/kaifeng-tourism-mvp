"""Maintenance drafts, publication history and revisions for relation rows."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0010_maintenance"
down_revision = "0008_itinerary"
branch_labels = None
depends_on = None

KINDS = "'place', 'program', 'show_session', 'opening_rule', 'food', 'vendor', 'food_supply', 'price_rule', 'ticket_product', 'ticket_coverage', 'place_entrance', 'catalog_item', 'source', 'fact_evidence'"


def upgrade():
    op.create_table(
        "content_change_sets",
        sa.Column("change_set_id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="draft"),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("source_note", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('draft', 'validated', 'published', 'rejected')", name="ck_change_set_status"),
    )
    op.create_table(
        "content_changes",
        sa.Column("change_id", sa.Uuid(), primary_key=True),
        sa.Column("change_set_id", sa.Uuid(), sa.ForeignKey("content_change_sets.change_set_id"), nullable=False),
        sa.Column("object_type", sa.Text(), nullable=False),
        sa.Column("object_id", sa.Text(), nullable=False),
        sa.Column("operation", sa.Text(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("base_revision", sa.Integer()),
        sa.Column("validation", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(f"object_type IN ({KINDS})", name="ck_content_change_type"),
        sa.CheckConstraint("operation IN ('create', 'update', 'withdraw')", name="ck_content_change_operation"),
    )
    op.create_index("ix_content_changes_change_set_id", "content_changes", ["change_set_id"])
    for table in ("ticket_coverages", "fact_evidence"):
        op.add_column(table, sa.Column("revision", sa.Integer(), nullable=False, server_default="1"))
        op.add_column(table, sa.Column("publish_status", sa.Text(), nullable=False, server_default="published"))
        op.create_check_constraint(f"{table}_publish_status_check", table, "publish_status IN ('draft', 'published', 'withdrawn')")
    op.add_column("catalog_items", sa.Column("revision", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("content_revisions", sa.Column("before_snapshot", JSONB()))
    op.add_column("content_revisions", sa.Column("change_set_id", sa.Uuid(), sa.ForeignKey("content_change_sets.change_set_id")))
    op.create_index("ix_content_revisions_change_set_id", "content_revisions", ["change_set_id"])
    op.drop_constraint("content_revisions_origin_check", "content_revisions", type_="check")
    op.create_check_constraint("content_revisions_origin_check", "content_revisions", "origin IN ('legacy_import', 'legacy_revision', 'maintenance')")


def downgrade():
    # Maintenance rows have no representation in the pre-maintenance schema.
    op.execute("DELETE FROM content_revisions WHERE origin = 'maintenance'")
    op.drop_constraint("content_revisions_origin_check", "content_revisions", type_="check")
    op.create_check_constraint("content_revisions_origin_check", "content_revisions", "origin IN ('legacy_import', 'legacy_revision')")
    op.drop_index("ix_content_revisions_change_set_id", "content_revisions")
    op.drop_column("content_revisions", "change_set_id")
    op.drop_column("content_revisions", "before_snapshot")
    op.drop_column("catalog_items", "revision")
    for table in ("ticket_coverages", "fact_evidence"):
        op.drop_constraint(f"{table}_publish_status_check", table, type_="check")
        op.drop_column(table, "publish_status")
        op.drop_column(table, "revision")
    op.drop_index("ix_content_changes_change_set_id", "content_changes")
    op.drop_table("content_changes")
    op.drop_table("content_change_sets")
