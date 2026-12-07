from pathlib import Path

TESTS = Path(__file__).resolve().parent


def test_legacy_snapshot_is_only_reached_through_fixture():
    """data/tourism.sqlite3 只在本机，云端检查没有；直接写路径的用例在云端会失败。"""
    allowed = {TESTS / "conftest.py", Path(__file__).resolve()}
    offenders = [str(path.relative_to(TESTS)) for path in sorted(TESTS.rglob("*.py"))
                 if path not in allowed
                 and "tourism.sqlite3" in path.read_text(encoding="utf-8")]
    assert offenders == [], (
        f"{offenders} 直接引用了本机旧资料快照 data/tourism.sqlite3；"
        "请改用 conftest.py 的 legacy_snapshot 夹具（缺文件时自动跳过），并加 @pytest.mark.realdata")
