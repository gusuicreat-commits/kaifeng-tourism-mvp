import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0031_program_ticket_inclusions"
down_revision = "0030_unlimited_accounts"
branch_labels = None
depends_on = None

PRIOR_KINDS = (
    "'place', 'program', 'show_session', 'opening_rule', 'food', 'vendor', 'food_supply', "
    "'price_rule', 'ticket_product', 'ticket_coverage', 'place_entrance', 'catalog_item', "
    "'source', 'fact_evidence', 'regular_opening_rule', 'regular_show_session'"
)


def upgrade():
    op.create_table(
        "program_ticket_inclusions",
        sa.Column("inclusion_id", sa.Text(), primary_key=True),
        sa.Column("program_id", sa.Text(), sa.ForeignKey("programs.program_id"), nullable=False),
        sa.Column("inclusion_status", sa.Text(), nullable=False),
        sa.Column("ticket_product_id", sa.Text(), sa.ForeignKey("ticket_products.ticket_product_id")),
        sa.Column("evidence_note", sa.Text()),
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
        sa.Column(
            "publish_status",
            sa.Text(),
            sa.CheckConstraint("publish_status IN ('draft', 'published', 'withdrawn')"),
            nullable=False,
            server_default="published",
        ),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("unresolved_refs", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("legacy_kind", sa.Text()),
        sa.Column("legacy_id", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "inclusion_status IN ('included_in_park_ticket', 'separate_ticket')",
            name="ck_program_ticket_inclusion_status",
        ),
    )
    op.create_index("ix_program_ticket_inclusions_program_id", "program_ticket_inclusions", ["program_id"])
    op.create_index("ix_program_ticket_inclusions_ticket_product_id", "program_ticket_inclusions", ["ticket_product_id"])
    op.drop_constraint("ck_content_change_type", "content_changes")
    op.create_check_constraint(
        "ck_content_change_type",
        "content_changes",
        f"object_type IN ({PRIOR_KINDS}, 'program_ticket_inclusion')",
    )


def downgrade():
    op.execute(
        "LOCK TABLE program_ticket_inclusions, content_changes, content_revisions, fact_evidence "
        "IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM program_ticket_inclusions)
               OR EXISTS (SELECT 1 FROM content_changes WHERE object_type = 'program_ticket_inclusion')
               OR EXISTS (SELECT 1 FROM content_revisions WHERE object_type = 'program_ticket_inclusion')
               OR EXISTS (SELECT 1 FROM fact_evidence WHERE object_type = 'program_ticket_inclusion') THEN
                RAISE EXCEPTION 'cannot downgrade 0031_program_ticket_inclusions while program_ticket_inclusion data or history exists';
            END IF;
        END $$;
    """)
    op.drop_constraint("ck_content_change_type", "content_changes")
    op.create_check_constraint("ck_content_change_type", "content_changes", f"object_type IN ({PRIOR_KINDS})")
    op.drop_index("ix_program_ticket_inclusions_ticket_product_id", table_name="program_ticket_inclusions")
    op.drop_index("ix_program_ticket_inclusions_program_id", table_name="program_ticket_inclusions")
    op.drop_table("program_ticket_inclusions")
