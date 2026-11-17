from pathlib import Path
import re
import subprocess
import sys

from tests.conftest import SERVER


def cells(line):
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def test_scenario_manifest_matches_every_draft_row_and_real_pytest_collection():
    draft = (SERVER.parent / "docs/rewrite/后端框架草案_v1.5.txt").read_text(encoding="utf-8")
    section = draft.split("## 10 用具体场景核对框架\n", 1)[1].split("### 10.1", 1)[0]
    expected = [cells(line) for line in section.splitlines() if line.startswith("| ")][1:]
    manifest = Path(__file__).with_name("scenarios.md").read_text(encoding="utf-8")
    rows = [cells(line) for line in manifest.splitlines() if line.startswith("| ")][2:]
    # The supplied v1.5 has 54 rows, including the two maintenance/resume scenarios, rather than the brief's 52.
    assert len(rows) == len(expected) == 54
    assert [row[:2] for row in rows] == expected

    result = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "tests"],
                            cwd=SERVER, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    collected = {"server/" + line.split("[", 1)[0] for line in result.stdout.splitlines() if line.startswith("tests/")}
    assert collected
    for number, row in enumerate(rows, 1):
        assert len(row) == 4, (number, row)
        tests, status = row[2:]
        name, _, reason = status.partition("；")
        assert name in {"covered", "partial", "not_applicable"}, (number, status)
        if name != "covered":
            assert reason.strip(), (number, "Partial and inapplicable rows require a reason")
        refs = []
        for entry in tests.split("<br>") if tests else []:
            match = re.fullmatch(r"`(server/tests/[^`]+\.py::[^`]+)`", entry.strip())
            assert match, (number, "Malformed test reference", entry)
            refs.append(match[1])
        assert refs or (name != "covered" and reason.strip()), (number, "Missing test or reason")
        assert not (set(refs) - collected), (number, set(refs) - collected)
    assert "模型理解质量另由 Claude 用真实模型留出验证" in manifest
