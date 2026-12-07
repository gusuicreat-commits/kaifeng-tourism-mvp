"""校验并发布本资料包到指定数据库。用法（在 server/ 下）：
python ../data/v2-patches/20261207-weekly-2/publish.py <数据库名或 SQLAlchemy 地址> [--dry-run]"""
import sys
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "server"))
from bianliang.content.maintenance.imports import create_change_set, parse_file  # noqa: E402
from bianliang.content.maintenance.service import changes_for, publish, validate_change_set  # noqa: E402

HERE = Path(__file__).parent
target, dry = sys.argv[1], "--dry-run" in sys.argv
url = target if "://" in target else f"postgresql+psycopg://bianliang@127.0.0.1:5433/{target}"
records = []
for kind in ("source", "regular_show_session"):
    records += parse_file((HERE / f"{kind}.json").read_bytes(), kind)
with Session(create_engine(url)) as session:
    change_set = create_change_set(session, records, title="D35 每周保鲜（2026-12-07）",
                                   source_note="清明上河园 12-07 版节目表、开封府官网首页节目表")
    validate_change_set(session, change_set.change_set_id)
    rows = changes_for(session, change_set.change_set_id)
    errors = [(r.object_type, r.object_id, e) for r in rows for e in r.validation["errors"]]
    warnings = [(r.object_type, r.object_id, w) for r in rows for w in r.validation["warnings"]]
    print(f"记录 {len(rows)}，错误 {len(errors)}，提示 {len(warnings)}")
    for row in errors + warnings:
        print(row)
    if errors or dry:
        session.rollback()
        sys.exit(1 if errors else 0)
    published, _ = publish(session, change_set.change_set_id)
    session.commit()
    print("已发布", published.change_set_id)
