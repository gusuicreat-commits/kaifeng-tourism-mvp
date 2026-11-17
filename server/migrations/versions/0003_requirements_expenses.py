"""Immutable requirements and expenses, and versioned question cards."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003_requirements_expenses"
down_revision = "0002_workspace"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trips", sa.Column("requirement_revision", sa.Integer(), server_default="0", nullable=False))
    op.add_column("trips", sa.Column("expense_revision", sa.Integer(), server_default="0", nullable=False))
    op.create_check_constraint("ck_trip_input_revisions", "trips", "requirement_revision >= 0 AND expense_revision >= 0")
    op.create_table(
        "requirement_revisions",
        sa.Column("revision_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("revision_no", sa.Integer(), nullable=False),
        sa.Column("base_revision_no", sa.Integer(), nullable=False),
        sa.Column("document", postgresql.JSONB(), nullable=False),
        sa.Column("changes", postgresql.JSONB(), nullable=False),
        sa.Column("rejected", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("trip_id", "revision_no", name="uq_requirement_revision"),
        sa.CheckConstraint("revision_no >= 1 AND base_revision_no = revision_no - 1", name="ck_requirement_revision"),
    )
    op.create_table(
        "question_instances",
        sa.Column("question_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("conversation_ref", sa.Text(), nullable=True),
        sa.Column("fields", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("card", postgresql.JSONB(), nullable=False),
        sa.Column("asked_at_revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), server_default="open", nullable=False),
        sa.Column("answered_revision", sa.Integer(), nullable=True),
        sa.Column("superseded_by_revision", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("cardinality(fields) > 0", name="ck_question_fields"),
        sa.CheckConstraint("asked_at_revision >= 0", name="ck_question_asked_revision"),
        sa.CheckConstraint("status IN ('open', 'answered', 'superseded', 'cancelled')", name="ck_question_status"),
        sa.CheckConstraint(
            "(status = 'answered' AND answered_revision IS NOT NULL AND answered_revision >= asked_at_revision "
            "AND superseded_by_revision IS NULL) OR "
            "(status = 'superseded' AND superseded_by_revision IS NOT NULL AND superseded_by_revision > asked_at_revision "
            "AND answered_revision IS NULL) OR "
            "(status IN ('open', 'cancelled') AND answered_revision IS NULL AND superseded_by_revision IS NULL)",
            name="ck_question_resolution",
        ),
    )
    op.create_index("ix_question_instances_trip_status", "question_instances", ["trip_id", "status"])
    op.create_table(
        "expense_records",
        sa.Column("expense_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("expense_revision", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("covered_dates", postgresql.ARRAY(sa.Date()), server_default="{}", nullable=False),
        sa.Column("covered_item_id", sa.Text(), sa.ForeignKey("catalog_items.item_id"), nullable=True),
        sa.Column("covered_label", sa.Text(), nullable=True),
        sa.Column("payment_scope", sa.Text(), nullable=True),
        sa.Column("outstanding_minor", sa.BigInteger(), nullable=True),
        sa.Column("corrects_expense_id", sa.Uuid(), sa.ForeignKey("expense_records.expense_id"), nullable=True),
        sa.Column("refund_of_expense_id", sa.Uuid(), sa.ForeignKey("expense_records.expense_id"), nullable=True),
        sa.Column("provenance", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("trip_id", "expense_revision", name="uq_expense_revision"),
        sa.CheckConstraint("expense_revision >= 1", name="ck_expense_revision"),
        sa.CheckConstraint("kind IN ('payment', 'correction', 'refund')", name="ck_expense_kind"),
        sa.CheckConstraint("amount_minor > 0", name="ck_expense_amount"),
        sa.CheckConstraint("currency = 'CNY'", name="ck_expense_currency"),
        sa.CheckConstraint(
            "category IN ('tickets', 'food', 'local_transport', 'lodging', 'intercity_transport', 'shopping', 'other')",
            name="ck_expense_category",
        ),
        sa.CheckConstraint(
            "(kind = 'payment' AND corrects_expense_id IS NULL AND refund_of_expense_id IS NULL) OR "
            "(kind = 'correction' AND corrects_expense_id IS NOT NULL AND refund_of_expense_id IS NULL) OR "
            "(kind = 'refund' AND corrects_expense_id IS NULL AND refund_of_expense_id IS NOT NULL)",
            name="ck_expense_reference",
        ),
        sa.CheckConstraint(
            "(kind = 'refund' AND payment_scope IS NULL AND outstanding_minor IS NULL) OR "
            "(kind <> 'refund' AND payment_scope IS NOT NULL AND ("
            "(payment_scope = 'full' AND outstanding_minor IS NULL) OR "
            "(payment_scope = 'partial' AND (outstanding_minor IS NULL OR outstanding_minor >= 0))))",
            name="ck_expense_scope",
        ),
    )
    for column in ("covered_item_id", "corrects_expense_id", "refund_of_expense_id"):
        op.create_index(f"ix_expense_records_{column}", "expense_records", [column])
    op.execute("""
        CREATE FUNCTION reject_trip_record_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% are immutable', TG_TABLE_NAME USING ERRCODE = '23514';
        END;
        $$
    """)
    for table in ("requirement_revisions", "expense_records"):
        op.execute(f"""
            CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION reject_trip_record_mutation()
        """)


def downgrade() -> None:
    op.drop_table("expense_records")
    op.drop_table("question_instances")
    op.drop_table("requirement_revisions")
    op.execute("DROP FUNCTION reject_trip_record_mutation()")
    op.drop_constraint("ck_trip_input_revisions", "trips", type_="check")
    op.drop_column("trips", "expense_revision")
    op.drop_column("trips", "requirement_revision")
