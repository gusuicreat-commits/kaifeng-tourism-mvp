import sqlalchemy as sa
from alembic import op


revision = "0019_ticket_validity_days"
down_revision = "0018_agent_model_calls"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("ticket_products", sa.Column("validity_days", sa.Integer(), nullable=False, server_default="1"))
    op.create_check_constraint("ticket_products_validity_days_positive", "ticket_products", "validity_days >= 1")


def downgrade():
    op.drop_constraint("ticket_products_validity_days_positive", "ticket_products", type_="check")
    op.drop_column("ticket_products", "validity_days")
