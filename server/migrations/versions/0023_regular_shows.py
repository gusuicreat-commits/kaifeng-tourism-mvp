import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "0023_regular_shows"
down_revision = "0022_candidate_variants"
branch_labels = None
depends_on = None

PRIOR_KINDS = (
    "'place', 'program', 'show_session', 'opening_rule', 'food', 'vendor', 'food_supply', "
    "'price_rule', 'ticket_product', 'ticket_coverage', 'place_entrance', 'catalog_item', 'source', 'fact_evidence', 'regular_opening_rule'"
)


def upgrade():
    op.alter_column("show_sessions", "starts_at", nullable=True)
    op.create_check_constraint("ck_show_start_or_cancellation", "show_sessions", "starts_at IS NOT NULL OR (business_status = 'cancelled' AND ends_at IS NULL AND admission_deadline IS NULL)")
    op.create_table(
        "regular_show_sessions",
        sa.Column("regular_rule_id", sa.Text(), primary_key=True),
        sa.Column("program_id", sa.Text(), sa.ForeignKey("programs.program_id"), nullable=False),
        sa.Column("source_id", sa.Text(), sa.ForeignKey("sources.source_id"), nullable=False),
        sa.Column("stage_place_id", sa.Text(), sa.ForeignKey("places.place_id")),
        sa.Column("weekdays", ARRAY(sa.Integer()), nullable=False, server_default="{1,2,3,4,5,6,7}"),
        sa.Column("starts_time", sa.Time(), nullable=False),
        sa.Column("duration_min", sa.Integer()),
        sa.Column("admission_time", sa.Time()),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_to", sa.Date()),
        sa.Column("season_start_md", sa.Text()),
        sa.Column("season_end_md", sa.Text()),
        sa.Column("planning_status", sa.Text(), nullable=False),
        sa.Column("validation_status", sa.Text(), nullable=False),
        sa.Column("verification_method", sa.Text()),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("reviewer", sa.Text()),
        sa.Column("rights_status", sa.Text(), nullable=False),
        sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("business_status", sa.Text(), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True)),
        sa.Column("effective_to", sa.DateTime(timezone=True)),
        sa.Column("observed_at", sa.DateTime(timezone=True)),
        sa.Column("planning_note", sa.Text()),
        sa.Column("publish_status", sa.Text(), sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"),
                  nullable=False, server_default="published"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("unresolved_refs", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("legacy_kind", sa.Text()),
        sa.Column("legacy_id", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("cardinality(weekdays) > 0 AND weekdays <@ ARRAY[1,2,3,4,5,6,7]", name="ck_show_weekdays"),
        sa.CheckConstraint("valid_to IS NULL OR valid_to >= valid_from", name="ck_show_dates"),
        sa.CheckConstraint("(season_start_md IS NULL) = (season_end_md IS NULL)", name="ck_show_season"),
        sa.CheckConstraint("duration_min > 0", name="ck_show_duration"),
        sa.CheckConstraint("admission_time <= starts_time", name="ck_show_admission"),
    )
    for field in ("program_id", "source_id", "stage_place_id"):
        op.create_index(f"ix_regular_show_sessions_{field}", "regular_show_sessions", [field])
    op.drop_constraint("ck_content_change_type", "content_changes")
    op.create_check_constraint("ck_content_change_type", "content_changes",
                               f"object_type IN ({PRIOR_KINDS}, 'regular_show_session')")


def downgrade():
    op.drop_constraint("ck_content_change_type", "content_changes")
    op.create_check_constraint("ck_content_change_type", "content_changes", f"object_type IN ({PRIOR_KINDS})")
    op.alter_column("show_sessions", "starts_at", nullable=False)
    op.drop_constraint("ck_show_start_or_cancellation", "show_sessions")
    op.drop_table("regular_show_sessions")
