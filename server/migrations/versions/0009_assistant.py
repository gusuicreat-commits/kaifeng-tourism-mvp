"""Conversations, bounded Agent receipts and controlled change proposals."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0009_assistant"
down_revision = "0010_maintenance"
branch_labels = None
depends_on = None


def timestamps():
    return [sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()"))
            for name in ("created_at", "updated_at")]


def upgrade():
    op.create_table("conversations",
        sa.Column("conversation_id", sa.Uuid(), primary_key=True),
        sa.Column("owner_ref", sa.Text(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id")), *timestamps())
    for column in ("owner_ref", "trip_id"):
        op.create_index(f"ix_conversations_{column}", "conversations", [column])
    op.create_table("messages",
        sa.Column("message_id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("conversations.conversation_id"), nullable=False),
        sa.Column("role", sa.Text(), nullable=False), sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False), sa.Column("event_id", sa.Text()),
        sa.Column("turn_id", sa.Uuid()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")),
        sa.UniqueConstraint("conversation_id", "event_id", name="uq_message_event"),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_message_role"),
        sa.CheckConstraint("channel IN ('text', 'voice', 'card')", name="ck_message_channel"))
    op.create_index("ix_messages_conversation_id", "messages", ["conversation_id"])
    op.create_table("workflow_runs",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("conversations.conversation_id"), nullable=False, unique=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id")),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column("waiting_for", pg.JSONB(), nullable=False), sa.Column("versions", pg.JSONB(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")))
    op.create_table("agent_turns",
        sa.Column("turn_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("workflow_runs.run_id"), nullable=False),
        sa.Column("message_id", sa.Uuid(), sa.ForeignKey("messages.message_id"), nullable=False, unique=True),
        sa.Column("stage", sa.Text(), nullable=False), sa.Column("allowed_tools", pg.ARRAY(sa.Text()), nullable=False),
        *[sa.Column(name, pg.JSONB(), nullable=False) for name in
          ("context_digest", "tool_calls", "result", "applied", "rejected", "usage")],
        sa.Column("stop_reason", sa.Text(), nullable=False), sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")))
    op.create_foreign_key("fk_message_turn", "messages", "agent_turns", ["turn_id"], ["turn_id"])
    op.execute("""CREATE TRIGGER agent_turns_immutable BEFORE UPDATE OR DELETE ON agent_turns
                  FOR EACH ROW EXECUTE FUNCTION reject_trip_record_mutation()""")
    op.create_table("change_proposals",
        sa.Column("proposal_id", sa.Uuid(), primary_key=True),
        sa.Column("trip_id", sa.Uuid(), sa.ForeignKey("trips.trip_id"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False), sa.Column("payload", pg.JSONB(), nullable=False),
        sa.Column("group_id", sa.Uuid()), sa.Column("premise", pg.JSONB()),
        sa.Column("premise_status", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="open"),
        sa.Column("expected_versions", pg.JSONB(), nullable=False),
        sa.Column("source_turn_id", sa.Uuid(), sa.ForeignKey("agent_turns.turn_id", deferrable=True, initially="DEFERRED"), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True)), sa.Column("idempotency_key", sa.Text()),
        sa.Column("receipt", pg.JSONB()), *timestamps(),
        sa.UniqueConstraint("trip_id", "idempotency_key", name="uq_proposal_key"),
        sa.CheckConstraint("kind IN ('add_interest', 'change_priority', 'adopt_backup', 'remove_interest', 'relax_requirement')", name="ck_proposal_kind"),
        sa.CheckConstraint("premise_status IN ('not_needed', 'pending', 'satisfied', 'failed')", name="ck_proposal_premise"),
        sa.CheckConstraint("status IN ('open', 'accepted', 'rejected', 'expired')", name="ck_proposal_status"))
    op.create_index("ix_change_proposals_group_id", "change_proposals", ["group_id"])
    op.create_index("ix_proposal_trip_status", "change_proposals", ["trip_id", "status"])
    # S3 had no conversation writer; reject legacy opaque references instead of silently discarding them.
    op.alter_column("question_instances", "conversation_ref", type_=sa.Uuid(), postgresql_using="conversation_ref::uuid")
    op.create_foreign_key("fk_question_conversation", "question_instances", "conversations", ["conversation_ref"], ["conversation_id"])
    for table, column in (("messages", "turn_id"), ("workflow_runs", "trip_id"), ("agent_turns", "run_id"),
                          ("change_proposals", "source_turn_id"), ("question_instances", "conversation_ref")):
        op.create_index(f"ix_{table}_{column}", table, [column])
    op.add_column("interest_snapshots", sa.Column("is_partial", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.drop_constraint("uq_interest_snapshot_revision", "interest_snapshots", type_="unique")
    op.create_index("uq_interest_snapshot_revision", "interest_snapshots", ["trip_id", "basket_revision"],
                    unique=True, postgresql_where=sa.text("NOT is_partial"))


def downgrade():
    op.drop_index("uq_interest_snapshot_revision", "interest_snapshots")
    op.drop_column("interest_snapshots", "is_partial")
    op.create_unique_constraint("uq_interest_snapshot_revision", "interest_snapshots", ["trip_id", "basket_revision"])
    op.drop_constraint("fk_question_conversation", "question_instances", type_="foreignkey")
    op.drop_index("ix_question_instances_conversation_ref", "question_instances")
    op.alter_column("question_instances", "conversation_ref", type_=sa.Text(), postgresql_using="conversation_ref::text")
    op.drop_table("change_proposals")
    op.drop_constraint("fk_message_turn", "messages", type_="foreignkey")
    op.drop_table("agent_turns")
    op.drop_table("workflow_runs")
    op.drop_table("messages")
    op.drop_table("conversations")
