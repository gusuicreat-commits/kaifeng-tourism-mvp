import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from bianliang.providers.coordinates import gcj02_point

revision = "0032_expense_covered_stays"
down_revision = "0031_program_ticket_inclusions"
branch_labels = None
depends_on = None

# 旧付款看不出付款时那晚是哪家（付款后住宿改过、删过，或付款时还没定）：记成这个，任何住宿都对不上，
# 之后那晚定的住宿照算待付（总纲第 7 节 LP1：宁多算不少算）。与 bianliang.planning.costs.UNKNOWN_STAY 一致（有测试核对）。
UNKNOWN_STAY = {"unknown": True}


def stay_key(place):
    # 与 bianliang.planning.costs.stay_key 一致（有测试核对）；这里留一份，应用代码以后改了也不影响这次补的旧数据。
    point = None
    if place.get("lat") is not None and place.get("lon") is not None:
        converted = gcj02_point(place["lon"], place["lat"], place.get("coordinate_system"))
        point = (f"{converted[1]:.4f},{converted[0]:.4f}" if converted else
                 f"{place.get('coordinate_system')}:{float(place['lat']):.4f},{float(place['lon']):.4f}")
    return {"place_id": place.get("place_id") or None, "label": (place.get("label") or "").strip() or None, "point": point}


def backfill(records, overnights):
    """按记账先后补每笔住宿付款记在哪家名下。records 按行程、记账号排好，overnights 以 (行程, 晚上) 为键。"""
    effective, stays = {}, {}
    for record in records:
        root = record["corrects_expense_id"] or record["expense_id"]
        previous = effective.get(root) if record["kind"] == "correction" else None
        value = None
        if record["category"] == "lodging" and record["covered_dates"]:
            # 更正时原来就付过的晚上沿用原来的归属，只有这次新加的晚上按记账当时那晚定的住宿判断。
            old_nights = set(previous["covered_dates"]) if previous and previous["category"] == "lodging" else set()
            value = {}
            for night in sorted({day.isoformat() for day in record["covered_dates"]}):
                if night in old_nights:
                    if night in previous["covered_stays"]:
                        value[night] = previous["covered_stays"][night]
                    continue
                choice = overnights.get((record["trip_id"], night))
                # 那晚的住宿到现在都没改过、且在记账前就定了，才认得出是哪家。
                unchanged = choice is not None and choice["updated_at"] <= record["created_at"]
                value[night] = stay_key(choice["place"]) if unchanged else UNKNOWN_STAY
        effective[root] = {"category": record["category"], "covered_stays": value or {},
                           "covered_dates": {day.isoformat() for day in record["covered_dates"] or []}}
        if value:
            stays[record["expense_id"]] = value
    return stays


def upgrade():
    op.add_column("expense_records", sa.Column("covered_stays", JSONB()))
    connection = op.get_bind()
    records = connection.execute(sa.text(
        "SELECT expense_id, trip_id, kind, category, covered_dates, corrects_expense_id, created_at FROM expense_records "
        "WHERE kind <> 'refund' ORDER BY trip_id, expense_revision")).mappings().all()
    overnights = {(row["trip_id"], row["night_date"].isoformat()): row for row in connection.execute(sa.text(
        "SELECT trip_id, night_date, place, updated_at FROM overnight_choices")).mappings()}
    stays = backfill(records, overnights)
    if not stays:
        return
    # 费用记录平时不许改；只在补这一列时临时放开。
    op.execute("ALTER TABLE expense_records DISABLE TRIGGER expense_records_immutable")
    for expense_id, value in stays.items():
        connection.execute(sa.text("UPDATE expense_records SET covered_stays = CAST(:value AS jsonb) WHERE expense_id = :id"),
                           {"value": json.dumps(value, ensure_ascii=False), "id": expense_id})
    op.execute("ALTER TABLE expense_records ENABLE TRIGGER expense_records_immutable")
    # 升级前冻结的规划任务和候选按旧口径算住宿付款：费用版本加一，让它们过期、重新规划。
    connection.execute(sa.text("UPDATE trips SET expense_revision = expense_revision + 1 WHERE trip_id IN "
                               "(SELECT DISTINCT trip_id FROM expense_records WHERE covered_stays IS NOT NULL)"))


def downgrade():
    # 退回去会丢掉住宿付款记在哪家的记录，再升级也认不回来；有这类记录时不许退。
    op.execute("LOCK TABLE expense_records IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM expense_records WHERE covered_stays IS NOT NULL AND covered_stays <> 'null'::jsonb) THEN
                RAISE EXCEPTION 'cannot downgrade 0032_expense_covered_stays while lodging payments are bound to stays';
            END IF;
        END $$;
    """)
    op.drop_column("expense_records", "covered_stays")
