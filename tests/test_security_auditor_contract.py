"""Regression tests for the security auditor's false-positive fixes.

A security/validation tool legitimately CONTAINS the patterns it detects (in
docstrings, pattern-definition strings, and test fixtures). The auditor must
not flag those, while still catching real dangerous calls in normal skills.
These tests pin that behavior so it cannot silently regress."""

import importlib.util
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
AUDITOR = REPO_ROOT / "engineering" / "skill-security-auditor" / "scripts" / "skill_security_auditor.py"

spec = importlib.util.spec_from_file_location("skill_security_auditor", AUDITOR)
auditor = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules[spec.name] = auditor
spec.loader.exec_module(auditor)


def _make_skill(tmp_path, files: dict):
    (tmp_path / "SKILL.md").write_text("---\nname: t\ndescription: d\n---\n# T\n")
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return tmp_path


def _categories(report):
    return [f.category for f in report.findings]


def test_real_dangerous_call_is_detected(tmp_path):
    _make_skill(tmp_path, {"run.py": "import os\nos.system(user_input)\n"})
    report = auditor.scan_skill(tmp_path)
    assert "CMD-INJECT" in _categories(report)


def test_docstring_pattern_is_not_flagged(tmp_path):
    # The string content names os.system()/eval() but executes nothing.
    _make_skill(tmp_path, {"scorer.py": '"""Detects:\n- os.system() usage\n- eval(), exec() usage\n"""\nx = 1\n'})
    report = auditor.scan_skill(tmp_path)
    assert _categories(report) == [], _categories(report)


def test_test_fixtures_are_skipped(tmp_path):
    _make_skill(tmp_path, {"tests/test_x.py": "code = 'os.system(\"ls\")'\neval('1')\n"})
    report = auditor.scan_skill(tmp_path)
    assert _categories(report) == [], _categories(report)


def test_allowlist_suppresses_named_findings(tmp_path):
    _make_skill(tmp_path, {"run.py": "import os\nos.system(x)\n"})
    report = auditor.scan_skill(tmp_path)
    assert "CMD-INJECT" in _categories(report)
    (tmp_path / ".security-audit-allowlist").write_text("CMD-INJECT run.py  # intentional\n")
    report2 = auditor.scan_skill(tmp_path)
    assert "CMD-INJECT" not in _categories(report2)


def test_strict_high_verdict_matches_exit_code(tmp_path):
    _make_skill(tmp_path, {"run.py": "import importlib\nimportlib.import_module(user_input)\n"})
    normal = subprocess.run(
        [sys.executable, str(AUDITOR), str(tmp_path), "--json"],
        capture_output=True, text=True, check=False,
    )
    strict = subprocess.run(
        [sys.executable, str(AUDITOR), str(tmp_path), "--strict", "--json"],
        capture_output=True, text=True, check=False,
    )
    assert normal.returncode == 2
    assert json.loads(normal.stdout)["verdict"] == "WARN"
    assert strict.returncode == 1
    assert json.loads(strict.stdout)["verdict"] == "FAIL"


@pytest.mark.parametrize("verdict,high,code,expected", [
    ("PASS", 0, 0, "0"), ("WARN", 1, 2, "1"), ("PASS", 1, 0, "1"), ("PASS", 0, 1, "1"), ("FAIL", 1, 1, "1"),
])
def test_security_workflow_blocks_unless_clean_pass(tmp_path, verdict, high, code, expected):
    fake = tmp_path / "engineering/skill-security-auditor/scripts/skill_security_auditor.py"
    fake.parent.mkdir(parents=True)
    payload = {"verdict": verdict, "summary": {"critical": 0, "high": high, "info": 0, "total": high}, "findings": []}
    fake.write_text(f"import sys\nprint({json.dumps(payload)!r})\nsys.exit({code})\n")
    workflow = (REPO_ROOT / ".github/workflows/skill-security-audit.yml").read_text()
    step = workflow.split("      - name: Run security auditor on changed skills\n", 1)[1].split("      - name:", 1)[0]
    body = textwrap.dedent(step.split("        run: |\n", 1)[1])
    output = tmp_path / "output"
    env = {**os.environ, "SKILLS_JSON": json.dumps(["skills/example"]), "GITHUB_OUTPUT": str(output)}
    result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", body], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    lines = output.read_text().splitlines()
    Path(next(line.split("=", 1)[1] for line in lines if line.startswith("report_file="))).unlink()
    assert "exit_code=" + expected in lines
