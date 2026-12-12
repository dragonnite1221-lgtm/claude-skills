"""Run the workflow's Tessl review step against a fake CLI."""
import json
import os
from pathlib import Path
import subprocess
import textwrap

import pytest

ROOT = Path(__file__).resolve().parents[1]
JUDGE = {'normalizedScore': 0.5, 'evaluation': {'suggestions': []}}


def tessl_json(score):
    return json.dumps({'review': {'reviewScore': score}, 'descriptionJudge': JUDGE, 'contentJudge': JUDGE,
                       'validation': {'overallPassed': True, 'skillName': 'example'}})


@pytest.mark.parametrize('cli_exit,payload,exit_code,cell', [
    (0, tessl_json(95), '0', '**95/100**'),
    (0, tessl_json(0), '1', '**0/100**'),
    (3, tessl_json(95), '1', '**N/A** | N/A | N/A | REVIEW ERROR'),
    (0, json.dumps({'review': {}}), '1', '**N/A** | N/A | N/A | REVIEW ERROR'),
    (0, tessl_json(87.5), '1', '**N/A** | N/A | N/A | REVIEW ERROR'),
])
def test_review_step_reports_errors_as_unavailable(tmp_path, cli_exit, payload, exit_code, cell):
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    tessl = bindir / 'tessl'
    tessl.write_text('#!/usr/bin/env python3\nimport os,sys\nprint("Terms banner")\nprint(os.environ["TESSL_JSON"])\nsys.exit(int(os.environ["FAKE_TESSL_EXIT"]))\n')
    tessl.chmod(0o755)
    output = tmp_path / 'output'
    env = {**os.environ, 'PATH': str(bindir) + os.pathsep + os.environ['PATH'], 'TESSL_JSON': payload,
           'FAKE_TESSL_EXIT': str(cli_exit), 'SKILLS_JSON': json.dumps(['skills/example']), 'GITHUB_OUTPUT': str(output)}
    workflow = (ROOT / '.github/workflows/skill-quality-review.yml').read_text()
    step = workflow.split('      - name: Review changed skills\n', 1)[1].split('      - name:', 1)[0]
    body = textwrap.dedent(step.split('        run: |\n', 1)[1])
    result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', body], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    lines = output.read_text().splitlines()
    assert 'exit_code=' + exit_code in lines
    report = Path(next(line.split('=', 1)[1] for line in lines if line.startswith('report_file=')))
    try:
        assert '| `skills/example` | ' + cell in report.read_text()
    finally:
        report.unlink()
