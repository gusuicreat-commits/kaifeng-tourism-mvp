import sqlalchemy as sa
from alembic import op

revision = "0024_accounts"
down_revision = "0023_regular_shows"
branch_labels = None
depends_on = None


def upgrade():
    timestamp = sa.DateTime(timezone=True)
    op.create_table("accounts",
        sa.Column("account_id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.Text(), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("verified_at", timestamp),
        sa.Column("agreement_version", sa.Text(), nullable=False),
        sa.Column("consented_at", timestamp, nullable=False, server_default=sa.func.now()))
    op.create_table("account_email_tokens",
        sa.Column("token_hash", sa.Text(), primary_key=True),
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("accounts.account_id"), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.UniqueConstraint("account_id", "purpose"),
        sa.CheckConstraint("purpose IN ('verify', 'reset')", name="ck_account_email_token_purpose"))
    op.create_table("account_sessions",
        sa.Column("token_hash", sa.Text(), primary_key=True),
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("accounts.account_id"), nullable=False),
        sa.Column("created_at", timestamp, nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", timestamp, nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.Column("device", sa.Text(), nullable=False))
    op.create_index("ix_account_sessions_account_id", "account_sessions", ["account_id"])
    op.create_table("guest_identities",
        sa.Column("token_hash", sa.Text(), primary_key=True),
        sa.Column("guest_id", sa.Uuid(), unique=True, nullable=False),
        sa.Column("expires_at", timestamp, nullable=False))
    op.create_table("assistant_daily_usage",
        sa.Column("owner_ref", sa.Text(), primary_key=True),
        sa.Column("usage_date", sa.Date(), primary_key=True),
        sa.Column("turns", sa.Integer(), nullable=False))


def downgrade():
    for table in ("assistant_daily_usage", "guest_identities", "account_sessions", "account_email_tokens", "accounts"):
        op.drop_table(table)
