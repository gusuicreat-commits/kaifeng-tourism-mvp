import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "0016_regular_opening_rules"
down_revision = "0015_message_outcomes"
branch_labels = None
depends_on = None

PRIOR_KINDS = (
    "'place', 'program', 'show_session', 'opening_rule', 'food', 'vendor', 'food_supply', "
    "'price_rule', 'ticket_product', 'ticket_coverage', 'place_entrance', 'catalog_item', 'source', 'fact_evidence'"
)


def upgrade():
    op.create_table(
        "regular_opening_rules",
        sa.Column("regular_rule_id", sa.Text(), primary_key=True),
        sa.Column("place_id", sa.Text(), sa.ForeignKey("places.place_id"), nullable=False),
        sa.Column("weekdays", ARRAY(sa.Integer()), nullable=False, server_default="{1,2,3,4,5,6,7}"),
        sa.Column("opens_time", sa.Time()),
        sa.Column("closes_time", sa.Time()),
        sa.Column("last_entry_time", sa.Time()),
        sa.Column("closes_next_day", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_entry_next_day", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("closed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_to", sa.Date()),
        sa.Column("season_start_md", sa.Text()),
        sa.Column("season_end_md", sa.Text()),
        sa.Column("reentry", sa.Text(), nullable=False, server_default="unknown"),
        sa.Column("reservation", sa.Text(), nullable=False, server_default="unknown"),
        sa.Column("ticket_required", sa.Boolean()),
        sa.Column("ticket_scope", sa.Text()),
        sa.Column("raw_text", sa.Text()),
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
        sa.CheckConstraint("cardinality(weekdays) > 0 AND weekdays <@ ARRAY[1,2,3,4,5,6,7]", name="ck_regular_weekdays"),
        sa.CheckConstraint("valid_to IS NULL OR valid_to >= valid_from", name="ck_regular_valid_dates"),
        sa.CheckConstraint("(season_start_md IS NULL) = (season_end_md IS NULL)", name="ck_regular_season_pair"),
    )
    op.create_index("ix_regular_opening_rules_place_id", "regular_opening_rules", ["place_id"])
    op.drop_constraint("ck_content_change_type", "content_changes")
    op.create_check_constraint("ck_content_change_type", "content_changes",
                               f"object_type IN ({PRIOR_KINDS}, 'regular_opening_rule')")


def downgrade():
    op.drop_constraint("ck_content_change_type", "content_changes")
    op.create_check_constraint("ck_content_change_type", "content_changes", f"object_type IN ({PRIOR_KINDS})")
    op.drop_table("regular_opening_rules")
