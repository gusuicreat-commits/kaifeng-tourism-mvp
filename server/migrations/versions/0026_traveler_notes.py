from alembic import op
import sqlalchemy as sa


revision = "0026_traveler_notes"
down_revision = "0027_basket_item_source"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "traveler_notes",
        sa.Column("note_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("quote", sa.Text()),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_message_id", sa.Uuid(), sa.ForeignKey("messages.message_id")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.CheckConstraint("char_length(btrim(text)) > 0 AND char_length(text) <= 40", name="ck_traveler_note_text"),
        sa.CheckConstraint("(source = 'manual' AND quote IS NULL AND source_message_id IS NULL) OR "
                           "(source = 'chat' AND quote IS NOT NULL AND char_length(quote) BETWEEN 1 AND 120 "
                           "AND source_message_id IS NOT NULL)", name="ck_traveler_note_source"),
    )
    op.create_index("ix_traveler_notes_trip_id", "traveler_notes", ["trip_id"])
    op.create_index("ix_traveler_notes_source_message_id", "traveler_notes", ["source_message_id"])


def downgrade():
    op.drop_table("traveler_notes")
