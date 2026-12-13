"""校验本资料包；只有带 --apply 才写入。用法（在 server/ 下）：
python ../data/v2-patches/20261213-weekly-3/publish.py <数据库名或 SQLAlchemy 地址> [--apply]"""
import argparse
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path.cwd()))
from bianliang.content.maintenance.imports import create_change_set, parse_file  # noqa: E402
from bianliang.content.maintenance.service import changes_for, check_revisions, publish, validate_change_set  # noqa: E402
from bianliang.planning.gap_recheck import recheck_gaps  # noqa: E402

HERE = Path(__file__).parent
parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
parser.add_argument("database")
parser.add_argument("--apply", action="store_true", help="校验通过后写入；不带则只校验、不写库")
args = parser.parse_args()
url = args.database if "://" in args.database else f"postgresql+psycopg://bianliang@127.0.0.1:5433/{args.database}"
records = []
for kind in ("source", "regular_show_session", "program_ticket_inclusion", "regular_opening_rule"):
    records += parse_file((HERE / f"{kind}.json").read_bytes(), kind)
with Session(create_engine(url)) as session:
    if not session.scalar(text("SELECT to_regclass('program_ticket_inclusions')")):
        sys.exit("目标库没有 program_ticket_inclusions；需先完成 0031_program_ticket_inclusions。未写入。")
    change_set = create_change_set(session, records, title="D36 每周保鲜与开封府夜游暂停（2026-12-13）",
                                   source_note="清明上河园节目单及三日票条款、开封府节目表及夜游公告")
    validate_change_set(session, change_set.change_set_id)
    rows = changes_for(session, change_set.change_set_id)
    errors = [(r.object_type, r.object_id, e) for r in rows for e in r.validation["errors"]]
    warnings = [(r.object_type, r.object_id, w) for r in rows for w in r.validation["warnings"]]
    print(f"记录 {len(rows)}，错误 {len(errors)}，提示 {len(warnings)}")
    for row in errors + warnings:
        print(row)
    if errors or not args.apply:
        if not errors:
            # 目标库版本与资料包不一致时，只校验也要报出来；写入时由 publish() 按它自己的加锁顺序复核。
            check_revisions(session, rows)
        session.rollback()
        print("未写入" + ("（有错误）" if errors else "（只校验；写入请加 --apply）"))
        sys.exit(1 if errors else 0)
    # 发布和缺口重检同一事务（维护接口发布后也会重检，让等资料的游客能继续生成）；任一步失败整体回滚，可直接重跑。
    published, objects = publish(session, change_set.change_set_id)
    rechecked = recheck_gaps(session, objects, change_set_id=published.change_set_id)
    session.commit()
    print("已发布", published.change_set_id, "缺口重检", rechecked)
