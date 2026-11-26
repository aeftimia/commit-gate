"""The hooks as git runs them, in temporary repositories: commits through shim hooks that call the same commands pre-commit
would, and pushes end to end through `commit-gate pre-push` and real pre-commit. gitleaks is replaced by a recording stub."""
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from commit_gate import checks, cli, gitleaks

PROJECT = Path(__file__).resolve().parent.parent
TERM = 'ZEBRA'
MAX_KB = 64
HOOKS = yaml.safe_load((PROJECT / '.pre-commit-hooks.yaml').read_text())
GATE = f'{shlex.quote(sys.executable)} -m commit_gate'


def run(repo, *args):
    subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True)


def attempt(repo, *args):
    """A git command as a person would type it, hooks and all."""
    return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, check=False)  # callers read the exit code


def refused(done, *reasons):
    said = done.stdout + done.stderr
    return done.returncode != 0 and all(reason in said for reason in reasons)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository with a terms file, the commit hooks as shims, a pre-commit config with the push hooks (as `repo: local`
    entries, so nothing is fetched), commit-gate's pre-push hook installed, and `origin`, a bare repository holding `main`."""
    root = tmp_path / 'repo'
    root.mkdir()
    run(root, 'init', '-q', '-b', 'main')
    run(root, 'config', 'user.email', 'test@example.com')
    run(root, 'config', 'user.name', 'Test')
    (root / '.claude').mkdir()
    (root / '.claude' / 'commit-gate-terms.txt').write_text(f'# what stays out\n\\b{TERM}\\b\n')
    (root / '.gitignore').write_text('.claude/\n')
    push_hooks = [hook for hook in HOOKS if hook['id'] == 'withheld-terms-push']
    (root / '.pre-commit-config.yaml').write_text(yaml.safe_dump({'repos': [{'repo': 'local', 'hooks': [
        dict(hook, entry=hook['entry'].replace('commit-gate', GATE, 1), args=['--max-kb', str(MAX_KB)], language='unsupported')
        for hook in push_hooks]}]}))
    run(root, 'add', '-A')
    run(root, 'commit', '-q', '-m', 'start')
    for hook in HOOKS:
        if hook['entry'].startswith('commit-gate terms ') and hook['stages'] != ['pre-push']:
            stage = hook['stages'][0]
            arguments = ' "$1"' if stage == 'commit-msg' else ''
            (root / '.git' / 'hooks' / stage).write_text(f'#!/bin/sh\n{hook["entry"].replace("commit-gate", GATE, 1)}{arguments}\n')
            (root / '.git' / 'hooks' / stage).chmod(0o755)
    monkeypatch.chdir(root)
    assert cli.main(['install-pre-push']) == 0
    monkeypatch.setenv('PRE_COMMIT_HOME', str(tmp_path / 'pre-commit-home'))
    remote = tmp_path / 'origin.git'
    run(tmp_path, 'init', '-q', '--bare', str(remote))
    run(root, 'remote', 'add', 'origin', str(remote))
    run(root, 'push', '-q', '--no-verify', 'origin', 'main')
    return root


def commit(repo, name, text, message='notes'):
    (repo / name).write_text(text)
    run(repo, 'add', name)
    run(repo, 'commit', '-q', '--no-verify', '-m', message)


def test_a_term_is_refused_in_a_file_its_path_and_a_message(repo):
    (repo / 'notes.md').write_text(f'fine\npaid from the {TERM} balance\n')
    run(repo, 'add', 'notes.md')
    assert refused(attempt(repo, 'commit', '-m', 'notes'), 'notes.md:2 matches withheld term 1 of .claude/commit-gate-terms.txt')
    run(repo, 'reset', '-q')
    (repo / f'{TERM}.md').write_text('harmless\n')
    run(repo, 'add', f'{TERM}.md')
    assert refused(attempt(repo, 'commit', '-m', 'x'), f'the path {TERM}.md:1')
    run(repo, 'reset', '-q')
    assert refused(attempt(repo, 'commit', '--allow-empty', '-m', f'the {TERM} funds'), 'the commit message:1')
    done = attempt(repo, 'commit', '--allow-empty', '-m', 'clean')
    assert done.returncode == 0, done.stderr


def test_files_no_term_could_be_read_in_are_refused(repo):
    (repo / 'weights.bin').write_bytes(b'\x80\x02\x00\x00weights')
    (repo / 'utf16.txt').write_text(f'{TERM}\n', encoding='utf-16')
    (repo / 'latin1.txt').write_bytes(b'caf\xe9\n')
    run(repo, 'add', '.')
    assert refused(attempt(repo, 'commit', '-m', 'x'), 'weights.bin is a binary file', 'utf16.txt is a binary file', 'latin1.txt is not UTF-8')


def test_odd_paths_and_submodule_paths_are_read(repo):
    blob = subprocess.run(['git', '-C', str(repo), 'hash-object', '-w', '--stdin'], input=b'x\n', capture_output=True, check=True).stdout.strip()
    subprocess.run([b'git', b'-C', bytes(repo), b'update-index', b'--add', b'--cacheinfo', b'100644,' + blob + b',caf\xe9.md'],
                   capture_output=True, check=True)  # macOS makes no file of this name, so it goes straight into the index
    assert refused(attempt(repo, 'commit', '-m', 'x'), 'the path caf\\xe9.md is not UTF-8')
    run(repo, 'reset', '-q')
    head = attempt(repo, 'rev-parse', 'HEAD').stdout.strip()
    run(repo, 'update-index', '--add', '--cacheinfo', f'160000,{head},vendor/{TERM}')
    assert refused(attempt(repo, 'commit', '-m', 'x'), f'the path vendor/{TERM}:1')


def test_with_no_terms_file_every_commit_is_refused(repo):
    (repo / '.claude' / 'commit-gate-terms.txt').unlink()
    assert refused(attempt(repo, 'commit', '--allow-empty', '-m', 'x'), 'commit-gate-terms.txt is not there')


def test_a_linked_worktree_uses_the_main_checkouts_terms(repo, tmp_path):
    side = tmp_path / 'side'
    run(repo, 'worktree', 'add', '-q', '-b', 'side', str(side))
    (side / 'notes.md').write_text(f'{TERM}\n')
    run(side, 'add', 'notes.md')
    assert refused(attempt(side, 'commit', '-m', 'x'), 'notes.md:1 matches withheld term 1')


def test_the_scissors_cut_follows_git(repo):
    message = repo / 'MSG'
    message.write_text(f'fine\n# ------------------------ >8 ------------------------\n# Do not modify.\n-{TERM} removed\n')
    assert checks.message_text(repo, message) == 'fine\n'  # `commit -v`: the diff after the scissors is not the message
    message.write_text(f'fine\n# ------------------------ >8 ------------------------\n{TERM}\n')  # -m or -F keep it
    assert TERM in checks.message_text(repo, message)
    message.write_text(f'fine\n# Untracked files:\n#\t{TERM}.md\n')  # git's status block in an editor commit is not recorded
    assert checks.message_text(repo, message) == 'fine\n'
    run(repo, 'config', 'core.commentString', '//')
    message.write_text('fine\n// ------------------------ >8 ------------------------\n// Ne pas modifier.\n-x\n')
    assert checks.message_text(repo, message) == 'fine\n'


def test_a_push_reads_every_commit_ref_and_tag_it_publishes(repo):
    commit(repo, 'notes.md', f'{TERM}\n')
    run(repo, 'rm', '-q', 'notes.md')
    run(repo, 'commit', '-q', '--no-verify', '-m', 'drop it')
    assert refused(attempt(repo, 'push', 'origin', 'main'), 'notes.md:1 matches withheld term 1')  # added, then removed
    assert attempt(repo, 'ls-remote', 'origin', 'main').stdout.split()[0] != attempt(repo, 'rev-parse', 'main').stdout.strip()
    run(repo, 'reset', '-q', '--hard', 'origin/main')
    done = attempt(repo, 'push', '-q', 'origin', 'main:refs/heads/fine')  # no new commit: pre-commit's own hook would run nothing
    assert done.returncode == 0, done.stderr
    assert refused(attempt(repo, 'push', 'origin', f'main:refs/heads/{TERM}'), f'the ref name refs/heads/{TERM}')
    run(repo, 'tag', '-a', 'inner', '-m', f'the {TERM} release')
    run(repo, 'tag', '-a', 'outer', 'inner', '-m', 'wraps it')
    run(repo, 'tag', '-d', 'inner')
    assert refused(attempt(repo, 'push', 'origin', 'outer'), 'the message of tag')  # on a published commit, in a chain
    run(repo, 'tag', '-d', 'outer')
    head = attempt(repo, 'rev-parse', 'HEAD').stdout.strip()
    bare = subprocess.run(['git', '-C', str(repo), 'mktag'], input=f'object {head}\ntype commit\ntag bare\ntagger T <t@example.com> 0 +0000\n',
                          capture_output=True, text=True, check=True).stdout.strip()  # a tag object with no message at all
    run(repo, 'update-ref', 'refs/tags/bare', bare)
    done = attempt(repo, 'push', '-q', 'origin', 'bare')
    assert done.returncode == 0, done.stderr
    run(repo, 'commit', '-q', '--allow-empty', '-m', 'clean')
    run(repo, 'switch', '-q', '-c', 'side')
    commit(repo, 'side.md', f'{TERM}\n')
    run(repo, 'switch', '-q', 'main')
    assert refused(attempt(repo, 'push', 'origin', 'main', 'side'), 'side.md:1')  # the second ref is read too


def test_a_push_reads_sizes_and_new_histories(repo):
    commit(repo, 'rows.jsonl', 'x' * (MAX_KB * 1024 + 1))
    run(repo, 'rm', '-q', 'rows.jsonl')
    run(repo, 'commit', '-q', '--no-verify', '-m', 'drop rows')
    assert refused(attempt(repo, 'push', 'origin', 'main'), f'rows.jsonl is {MAX_KB} KB in a pushed commit, over the {MAX_KB} KB limit')
    run(repo, 'reset', '-q', '--hard', 'origin/main')
    tree = attempt(repo, 'rev-parse', 'HEAD^{tree}').stdout.strip()
    orphan = subprocess.run(['git', '-C', str(repo), 'commit-tree', tree, '-m', f'{TERM}'], capture_output=True, text=True, check=True).stdout.strip()
    assert refused(attempt(repo, 'push', 'origin', f'{orphan}:refs/heads/x'), 'the message of commit')  # a history new to the remote


def test_pushes_nothing_could_read_are_refused(repo):
    run(repo, 'tag', 'lwtree', 'HEAD^{tree}')
    run(repo, 'tag', '-a', 'antree', 'HEAD^{tree}', '-m', 'a tree')
    blob = subprocess.run(['git', '-C', str(repo), 'hash-object', '-w', '--stdin'], input='x\n', capture_output=True, text=True, check=True).stdout.strip()
    run(repo, 'tag', 'lwblob', blob)
    for tag, kind in [('lwtree', 'tree'), ('antree', 'tree'), ('lwblob', 'blob')]:
        assert refused(attempt(repo, 'push', 'origin', tag), f'refs/tags/{tag} points at a {kind}, not a commit'), tag
    assert attempt(repo, 'ls-remote', '--tags', 'origin').stdout == ''
    head = attempt(repo, 'rev-parse', 'HEAD').stdout.strip()
    assert 'white space' in checks.push_problems(repo, checks.Push('/tmp/a remote.git', [['HEAD', head, 'refs/heads/x', '0' * 40]]))[0]
    run(repo, 'config', 'remote.origin/x.url', '/elsewhere.git')  # `git remote add` refuses this name; config does not
    assert 'remotes named under it (origin/x)' in checks.push_problems(repo, checks.Push('origin', []))[0]


def test_the_push_hooks_refuse_to_run_without_commit_gates_pre_push(repo, monkeypatch):
    monkeypatch.delenv(checks.PUSH_ENV, raising=False)
    with pytest.raises(RuntimeError, match='commit-gate install-pre-push'):
        checks.Push.from_env()


@pytest.fixture
def stub_gitleaks(tmp_path, monkeypatch):
    """A gitleaks that logs each call (its arguments and standard input) and fails when its input says LEAK."""
    log = tmp_path / 'gitleaks.log'
    stub = tmp_path / 'gitleaks'
    stub.write_text(f'#!/bin/sh\necho "$*" >> {log}\nif [ "$1" = stdin ]; then\n  input=$(cat)\n  echo "  $input" >> {log}\n'
                    '  case $input in *LEAK*) exit 1;; esac\nfi\nexit 0\n')
    stub.chmod(0o755)
    monkeypatch.setattr(gitleaks, 'binary', lambda directory: stub)
    return log


def test_gitleaks_reads_the_staged_changes_the_message_and_the_push(repo, stub_gitleaks):
    assert gitleaks.problems(repo, 'pre-commit', None) == []
    assert stub_gitleaks.read_text().startswith('git --pre-commit --staged --config=')
    message = repo / 'MSG'
    message.write_text('the key is LEAK\n')
    assert gitleaks.problems(repo, 'commit-msg', None, message) == ['gitleaks stdin exited 1: see its findings above']
    run(repo, 'commit', '-q', '--allow-empty', '--no-verify', '-m', 'carries a LEAK')
    head = attempt(repo, 'rev-parse', 'HEAD').stdout.strip()
    stub_gitleaks.write_text('')
    push = checks.Push('origin', [['refs/heads/main', head, 'refs/heads/main', '0' * 40]])
    assert gitleaks.problems(repo, 'pre-push', None, push) == ['gitleaks stdin exited 1: see its findings above']
    assert stub_gitleaks.read_text().startswith(f'git --log-opts=--diff-merges=first-parent --branches --tags HEAD --remotes {head} --not --remotes=origin')
    (repo / '.gitleaksignore').write_text('anything\n')
    assert '.gitleaksignore exists' in gitleaks.problems(repo, 'pre-commit', None)[0]


def test_a_projects_gitleaks_tables_are_added_and_nothing_else(tmp_path):
    extra = tmp_path / 'extra.toml'
    extra.write_text('[[allowlists]]\ndescription = "x"\nregexes = [\'\'\'y\'\'\']\n')
    assert gitleaks.config(extra).endswith(extra.read_text())
    extra.write_text('title = "mine"\n')
    with pytest.raises(ValueError, match='title'):
        gitleaks.config(extra)


def test_every_platform_row_names_its_own_release_asset():
    for (system, machine), (asset, sha256) in gitleaks.RELEASES.items():
        assert asset.startswith(f'gitleaks_{gitleaks.VERSION}_{system.lower()}_') and len(sha256) == 64, (system, machine)


def test_the_pre_push_hook_calls_this_python():
    assert os.access(sys.executable, os.X_OK) and 'commit_gate pre-push' in cli.PRE_PUSH


def test_installing_replaces_a_linked_hook_without_writing_through_it(repo, tmp_path):
    target = tmp_path / 'old-hook'
    target.write_text('#!/bin/sh\nexit 0\n')
    hook = repo / '.git' / 'hooks' / 'pre-push'
    hook.unlink()
    hook.symlink_to(target)
    assert cli.main(['install-pre-push']) == 0
    assert not hook.is_symlink() and 'commit_gate pre-push' in hook.read_text()
    assert target.read_text() == '#!/bin/sh\nexit 0\n'


def test_a_remote_pushing_elsewhere_than_it_fetches_from_has_all_history_read(repo, tmp_path):
    # origin's tracking branches say what the fetch URL has; a separate pushurl may have nothing.
    commit(repo, 'notes.md', f'{TERM}\n')
    run(repo, 'push', '-q', '--no-verify', 'origin', 'main')
    run(repo, 'fetch', '-q', 'origin')
    public = tmp_path / 'public.git'
    run(tmp_path, 'init', '-q', '--bare', str(public))
    run(repo, 'remote', 'set-url', '--push', 'origin', str(public))
    run(repo, 'commit', '-q', '--allow-empty', '-m', 'clean')
    assert refused(attempt(repo, 'push', 'origin', 'main'), 'notes.md:1 matches withheld term 1')
    assert attempt(public, 'branch').stdout == ''


def test_submodule_paths_are_read_whatever_diff_ignore_submodules_says(repo):
    run(repo, 'config', 'diff.ignoreSubmodules', 'all')
    head = attempt(repo, 'rev-parse', 'HEAD').stdout.strip()
    run(repo, 'update-index', '--add', '--cacheinfo', f'160000,{head},vendor/{TERM}')
    assert refused(attempt(repo, 'commit', '-m', 'x'), f'the path vendor/{TERM}:1')


def test_the_cached_gitleaks_archive_is_checked_on_every_run(tmp_path, monkeypatch):
    asset, _ = gitleaks.RELEASES[(gitleaks.platform.system(), gitleaks.platform.machine())]
    monkeypatch.setattr(gitleaks, 'CACHE', tmp_path)
    (tmp_path / asset).write_bytes(b'not the release')
    with pytest.raises(RuntimeError, match='does not match the published SHA-256'):
        gitleaks.binary(tmp_path)
