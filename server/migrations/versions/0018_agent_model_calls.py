import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision = "0018_agent_model_calls"
down_revision = "0017_visit_durations"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("agent_turns", sa.Column("model_calls", JSONB(), nullable=True))


def downgrade():
    op.drop_column("agent_turns", "model_calls")
