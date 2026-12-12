import re
from pathlib import Path


def test_field_patterns_only_accept_ascii_digits():
    # 审查发现：\d 也匹配全角等数字，“1１:00”能通过钟点检查却被规划器按别的口径解析。接口格式检查一律写 [0-9]。
    root = Path(__file__).resolve().parents[1] / "bianliang"
    offenders = [f"{path.relative_to(root)}:{number}"
                 for path in root.rglob("*.py")
                 for number, line in enumerate(path.read_text().splitlines(), 1)
                 if re.search(r'pattern=r?"[^"]*\\d', line)]
    assert offenders == [], f"字段格式里的 \\d 会接受全角数字，请改成 [0-9]：{offenders}"
