"""大宋御河与码头资料包：校验并发布到指定数据库。用法（在 server/ 下）：
PYTHONPATH=. ../.venv/bin/python ../data/v2-patches/20261202-yuhe/publish.py <数据库名> [--dry-run]"""
import json, sys
from collections import Counter
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from bianliang.content.maintenance.imports import create_change_set, parse_file
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set

HERE = Path(__file__).parent
database, dry = sys.argv[1], "--dry-run" in sys.argv
records = []
for kind in ("source", "place", "place_entrance"):
    records += parse_file((HERE / f"{kind}.json").read_bytes(), kind)
engine = create_engine(f"postgresql+psycopg://bianliang@127.0.0.1:5433/{database}")
with Session(engine) as session:
    change_set = create_change_set(session, records, title="大宋御河与码头位置",
                                   source_note="高德地点搜索坐标；开放时间与票价来源冲突，只写入说明文字，不建营业规则与价格")
    validate_change_set(session, change_set.change_set_id)
    rows = changes_for(session, change_set.change_set_id)
    errors = [(r.object_type, r.object_id, e) for r in rows for e in r.validation["errors"]]
    warnings = [(r.object_type, r.object_id, w) for r in rows for w in r.validation["warnings"]]
    print("记录：", dict(Counter(k for k, _ in records)), "状态：", change_set.status)
    for row in errors: print("错误", row)
    for row in warnings: print("提示", row)
    if errors or dry:
        session.rollback(); print("未发布（" + ("有错误" if errors else "试运行") + "）"); sys.exit(1 if errors else 0)
    published, _ = publish(session, change_set.change_set_id)
    session.commit()
    print("已发布", published.status, published.published_at.isoformat())
    # 第二步：给自动生成的目录项补分类与简介（目录项须在地点发布后才存在）
    from bianliang.content.maintenance.records import snapshot
    from bianliang.content import models as cm
    item = session.get(cm.CatalogItem, "place:pl_yh_dasong_yuhe")
    payload = {k: v for k, v in snapshot(item).items() if k not in ("revision", "publish_status", "created_at", "updated_at")}
    payload.update(category="scenic", summary=json.loads((HERE / "catalog_item.json").read_text())["summary"])
    second = create_change_set(session, [("catalog_item", {"operation": "update", "base_revision": item.revision,
                                                          "object_id": item.item_id, "payload": payload})],
                               title="大宋御河目录分类与简介", source_note="同上")
    validate_change_set(session, second.change_set_id)
    bad = [(r.object_id, e) for r in changes_for(session, second.change_set_id) for e in r.validation["errors"]]
    if bad:
        print("目录项错误", bad); sys.exit(1)
    publish(session, second.change_set_id)
    session.commit()
    print("目录项已更新")
