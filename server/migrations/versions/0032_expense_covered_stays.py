import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0032_expense_covered_stays"
down_revision = "0031_program_ticket_inclusions"
branch_labels = None
depends_on = None

# 那晚的住宿在付款之后改过，看不出付款时是哪家：记成这个，任何住宿都对不上，新住宿的钱照算待付（宁多算不少算）。
CHANGED_AFTER_PAYMENT = "付款后改过住宿"


def stay_key(place):
    # 与 bianliang.planning.costs.stay_key 一致；迁移不引用应用代码。
    if place.get("place_id"):
        return f"place:{place['place_id']}"
    label = (place.get("label") or "").strip()
    if place.get("lat") is None or place.get("lon") is None:
        return label
    return f"{label}|{place['lat']:.4f},{place['lon']:.4f}"


def upgrade():
    op.add_column("expense_records", sa.Column("covered_stays", JSONB()))
    # 以前的住宿付款没记是哪家：默认按付款时那晚定的那家；那晚的住宿付款后改过的看不出，按“付款后改过”记。
    connection = op.get_bind()
    rows = connection.execute(sa.text(
        "SELECT e.expense_id, d.night, o.place, o.updated_at <= e.created_at AS before "
        "FROM expense_records e CROSS JOIN LATERAL unnest(e.covered_dates) AS d(night) "
        "JOIN overnight_choices o ON o.trip_id = e.trip_id AND o.night_date = d.night "
        "WHERE e.kind <> 'refund' AND e.category = 'lodging'")).all()
    stays = {}
    for expense_id, night, place, before in rows:
        stays.setdefault(expense_id, {})[night.isoformat()] = stay_key(place) if before else CHANGED_AFTER_PAYMENT
    if not stays:
        return
    # 费用记录平时不许改；只在补这一列时临时放开。
    op.execute("ALTER TABLE expense_records DISABLE TRIGGER expense_records_immutable")
    for expense_id, value in stays.items():
        connection.execute(sa.text("UPDATE expense_records SET covered_stays = CAST(:value AS jsonb) WHERE expense_id = :id"),
                           {"value": json.dumps(value, ensure_ascii=False), "id": expense_id})
    op.execute("ALTER TABLE expense_records ENABLE TRIGGER expense_records_immutable")


def downgrade():
    op.drop_column("expense_records", "covered_stays")
