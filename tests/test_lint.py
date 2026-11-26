"""ruff on the Python and shellcheck on the pre-push hook `commit-gate install-pre-push` writes. Both tools are pinned in the
`dev` extra; a missing tool fails here rather than passing unchecked."""
import shlex
import subprocess
import sys
from pathlib import Path

from commit_gate import cli

ROOT = Path(__file__).resolve().parents[1]


def run(command):
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)  # the exit code is asserted


def test_ruff_finds_nothing():
    done = run([sys.executable, '-m', 'ruff', 'check', '--no-cache', '.'])
    assert done.returncode == 0, done.stdout + done.stderr


def test_shellcheck_finds_nothing_in_the_pre_push_hook(tmp_path):
    shellcheck = Path(sys.executable).parent/'shellcheck'
    assert shellcheck.exists(), f'no {shellcheck}: install the dev extra (pip install -e .[dev])'
    hook = tmp_path/'pre-push'
    hook.write_text(cli.PRE_PUSH.format(python=shlex.quote('/a path/with spaces/python')))
    done = run([str(shellcheck), '--format=gcc', str(hook)])
    assert done.returncode == 0, done.stdout + done.stderr
