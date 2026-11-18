import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0015_message_outcomes"
down_revision = "0014_amap_regeo"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("messages", sa.Column("outcome_lines", JSONB(), nullable=True))


def downgrade():
    op.drop_column("messages", "outcome_lines")
