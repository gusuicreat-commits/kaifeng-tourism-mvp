"""资料包守卫：只管 2026-12-07 起的新包（更早的包已发布完毕，不回头改）。"""
import json
from pathlib import Path

PATCHES = Path(__file__).resolve().parents[2] / "data/v2-patches"
NEW = sorted(path for path in PATCHES.iterdir() if path.is_dir() and path.name[:8] >= "20261207")


def regular_updates(patch):
    path = patch / "regular_show_session.json"
    records = json.loads(path.read_text(encoding="utf-8"))["records"] if path.is_file() else []
    return [record for record in records if record.get("operation") == "update"]


def test_regular_show_updates_keep_history():
    for patch in NEW:
        for record in regular_updates(patch):
            payload, where = record["payload"], f"{patch.name}/{record['object_id']}"
            assert not {"starts_time", "stage_place_id"} & set(payload), \
                f"{where}：改时间或舞台会让过去日期查不到当时的场次；旧记录只把 valid_to 截到换版前一天，另建新记录。"
            if payload.get("observed_at") is None and "valid_to" in payload:
                assert not payload.get("source_ids"), f"{where}：只做截止的旧记录不能挂新版来源作依据。"


def test_publish_scripts_confirm_and_recheck_gaps():
    for patch in NEW:
        script = patch / "publish.py"
        if script.is_file():
            text = script.read_text(encoding="utf-8")
            assert '"--apply"' in text, f"{patch.name}/publish.py：默认只校验，写库必须显式 --apply。"
            assert "check_revisions(" in text, f"{patch.name}/publish.py：只校验时也要核对目标库版本号。"
            assert "recheck_gaps(" in text, f"{patch.name}/publish.py：发布后要重检缺口，否则等资料的游客不能继续生成。"


def test_publish_commands_never_overwrite_backups():
    for patch in NEW:
        readme = patch / "README.md"
        lines = readme.read_text(encoding="utf-8").splitlines() if readme.is_file() else []
        for line in lines:
            if ".dump" in line and "date +" not in line and ("pg_dump" in line or "=" in line):
                raise AssertionError(f"{patch.name}/README.md：备份文件名要带时间，重跑发布命令不能盖掉发布前的备份。")


def test_publish_commands_stop_when_backup_fails():
    for patch in NEW:
        readme = patch / "README.md"
        text = readme.read_text(encoding="utf-8") if readme.is_file() else ""
        # 把 && 续行接成一条命令；写库命令和它的备份必须在同一条 && 链上。
        for line in text.replace("&&\n", "&& ").splitlines():
            if "publish.py" in line and "--apply" in line and not line.startswith("#"):
                assert "pg_dump" in line and "echo 备份 $f && " in line.split("pg_dump", 1)[1], \
                    f"{patch.name}/README.md：写库命令前面要接 pg_dump … && echo 备份 $f &&，备份失败就停。"
