from alembic import op
import sqlalchemy as sa


revision = "0030_unlimited_accounts"
down_revision = "0029_traveler_notes"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("accounts", sa.Column("unlimited_turns", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("accounts", "unlimited_turns")
