from alembic import op
from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB

revision = "0028_food_diet_labels"
down_revision = "0027_basket_item_source"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("foods", Column("diet_labels", JSONB, nullable=True))


def downgrade():
    op.drop_column("foods", "diet_labels")
