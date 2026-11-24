"""从发现页撤下爱思嘉·农业嘉年华的目录项；地点记录及其营业规则、证据保留。"""
import argparse
import json
from pathlib import Path
import sys

from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

PATCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(PATCH_DIR.parents[2] / "server"))

from bianliang.content import models as catalog  # noqa: E402
from bianliang.content.maintenance import service  # noqa: E402
from bianliang.content.maintenance.imports import create_change_set  # noqa: E402

ITEM_ID = "place:aisijia"
PLACE_ID = "aisijia"
NOTE = ("只有名称与待核地址，无介绍、图片、票价，作为空壳卡片撤出发现页与搜索；"
        "地点记录保留，补齐资料后再以新变更集上架。")


def published_places(session):
    return session.scalar(select(func.count()).select_from(catalog.CatalogItem).where(
        catalog.CatalogItem.item_type == "place", catalog.CatalogItem.publish_status == "published"))


def run(session):
    item = session.get(catalog.CatalogItem, ITEM_ID)
    place = session.get(catalog.Place, PLACE_ID)
    if item is None or place is None:
        raise ValueError("找不到爱思嘉的目录项或地点记录")
    before = published_places(session)
    if item.publish_status == "withdrawn":
        return {"skipped": "already_withdrawn", "published_place_cards": before}
    change_set = create_change_set(session, [("catalog_item", {
        "object_id": ITEM_ID, "operation": "withdraw", "base_revision": item.revision, "payload": {}})],
        title="撤下爱思嘉·农业嘉年华空壳卡片", source_note=NOTE)
    service.validate_change_set(session, change_set.change_set_id)
    if change_set.status != "validated":
        raise ValueError(f"校验未通过：{service.set_view(session, change_set)['errors']}")
    service.publish(session, change_set.change_set_id)
    session.refresh(item)
    session.refresh(place)
    return {"change_set_id": str(change_set.change_set_id), "catalog_item": item.publish_status,
            "place": place.publish_status, "published_place_cards": [before, published_places(session)]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("db_url")
    parser.add_argument("--dry-run", action="store_true", help="完整执行后回滚")
    args = parser.parse_args()
    url = make_url(args.db_url)
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    if (url.drivername != "postgresql+psycopg" or url.host != "127.0.0.1" or url.port != 5433
            or not url.database or url.database == "bianliang_dev" or url.query):
        parser.error("Use an explicit local PostgreSQL database on 127.0.0.1:5433 other than bianliang_dev")
    engine = create_engine(url, connect_args={"options": "-c timezone=Asia/Shanghai"})
    try:
        with Session(engine) as session:
            transaction = session.begin()
            result = run(session)
            if args.dry_run:
                transaction.rollback()
                result["dry_run"] = True
            else:
                transaction.commit()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
