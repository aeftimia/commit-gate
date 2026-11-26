"""commit-gate: the hooks pre-commit runs (`.pre-commit-hooks.yaml`), and git's own pre-push hook.

    commit-gate terms [--terms-file F] pre-commit | commit-msg <file> | pre-push --max-kb N
    commit-gate gitleaks [--config F] pre-commit | commit-msg <file> | pre-push
        The hooks; exit 1 refuses, 2 means the check itself failed (and refuses too).
    commit-gate pre-push <remote> <url>
        git's pre-push hook: refuses a push nothing could read (`checks.push_problems`), then runs pre-commit's pre-push
        stage with every pushed ref handed to the hooks (checks.PUSH_ENV).
    commit-gate install-pre-push
        Writes that hook into the repository's hooks directory, in place of pre-commit's own pre-push hook.
"""
import argparse
import os
import shlex
import subprocess
import sys
import traceback
from pathlib import Path

from . import gitleaks
from .checks import (DEFAULT_TERMS, PUSH_ENV, Push, git, message_terms, push_problems, pushed_terms, staged_terms,
                     withheld_terms)

PRE_PUSH = '#!/bin/sh\n# commit-gate pre-push hook, written by `commit-gate install-pre-push`.\nexec {python} -m commit_gate pre-push "$@"\n'


def refuse(problems, heading):
    if problems:
        print(f'{heading}\n\n  ' + '\n  '.join(problems), file=sys.stderr)
        return 1
    return 0


# Per stage: (the arguments after the root, from the parsed command line), for both hooks.
STAGE_ARGS = {
    'pre-commit': lambda args: (),
    'commit-msg': lambda args: (args.message_file,),
    'pre-push': lambda args: (Push.from_env(),),
}
PRECHECKS = {'pre-commit': lambda root: [], 'commit-msg': lambda root, message_file: [], 'pre-push': push_problems}
TERMS_CHECKS = {
    'pre-commit': lambda root, terms, args: staged_terms(root, terms),
    'commit-msg': lambda root, terms, args: message_terms(root, terms, args.message_file),
    'pre-push': lambda root, terms, args: push_problems(root, Push.from_env()) or pushed_terms(root, terms, Push.from_env(), args.max_kb),
}


def terms(args):
    root = Path.cwd()  # pre-commit runs hooks at the top of the working tree being committed in
    found = TERMS_CHECKS[args.stage](root, withheld_terms(root, args.terms_file), args)
    return refuse(found, f'commit-gate: withheld terms at git {args.stage}: this would publish what must not be.')


def leaks(args):
    root = Path.cwd()
    stage_args = STAGE_ARGS[args.stage](args)
    found = PRECHECKS[args.stage](root, *stage_args) or gitleaks.problems(root, args.stage, args.config, *stage_args)
    return refuse(found, f'commit-gate: gitleaks at git {args.stage}: this would publish what must not be.')


def pre_push(args):
    root = Path.cwd()  # git runs its hooks at the top of the working tree being pushed from
    push = Push.from_git(args.remote, sys.stdin.read())
    refused = refuse(push_problems(root, push), 'commit-gate: git pre-push refuses: nothing could read what this push publishes.')
    if refused or not push.objects:  # a push that only deletes remote refs publishes nothing
        return refused
    # `run`, not pre-commit's hook-impl: hook-impl runs no hook for a push that adds no new commit, and hands on only the first ref.
    command = [sys.executable, '-m', 'pre_commit', 'run', '--hook-stage', 'pre-push', '--all-files',
               '--remote-name', args.remote, '--remote-url', args.url]
    return subprocess.run(command, env={**os.environ, PUSH_ENV: push.to_env()}, check=False).returncode  # its exit code is the hook's


def install_pre_push(args):
    root = Path.cwd()
    hooks_path = subprocess.run(['git', 'config', '--get', 'core.hooksPath'], capture_output=True, text=True, check=False)  # exit 1: unset
    if hooks_path.returncode == 0:
        raise SystemExit(f'core.hooksPath is set ({hooks_path.stdout.strip()}); unset it first (pre-commit needs that too)')
    hook = Path(git(root, 'rev-parse', '--path-format=absolute', '--git-path', 'hooks').strip())/'pre-push'
    hook.unlink(missing_ok=True)  # a hook that is a link would otherwise be written through, into whatever it points at
    hook.write_text(PRE_PUSH.format(python=shlex.quote(sys.executable)))
    hook.chmod(0o755)
    print(f'wrote {hook}')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog='commit-gate', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    # Options follow the stage, since pre-commit appends a hook's `args` to its entry.
    for name, run, option in [('terms', terms, ('--terms-file', dict(type=Path, default=DEFAULT_TERMS,
                                                                       help='the withheld terms, relative to the main checkout'))),
                              ('gitleaks', leaks, ('--config', dict(help="the project's own [[rules]] and [[allowlists]] for gitleaks")))]:
        hook = sub.add_parser(name)
        hook.set_defaults(run=run)
        stages = hook.add_subparsers(dest='stage', required=True)
        message = stages.add_parser('commit-msg')
        message.add_argument('message_file', help='the file git holds the commit message in')
        for stage in [stages.add_parser('pre-commit'), message, stages.add_parser('pre-push')]:
            stage.add_argument(option[0], **option[1])
        if name == 'terms':
            stages.choices['pre-push'].add_argument('--max-kb', type=int, required=True, help='refuse a pushed file larger than this many KiB')
    hook = sub.add_parser('pre-push', help="git's pre-push hook; the pushed refs on standard input")
    hook.add_argument('remote', help='the name of the remote, or its URL when it has none')
    hook.add_argument('url')
    hook.set_defaults(run=pre_push)
    sub.add_parser('install-pre-push').set_defaults(run=install_pre_push)
    args = ap.parse_args(argv)
    return args.run(args)


def entry():
    try:
        code = main()
    except Exception:  # noqa: BLE001  any crash of the gate is reported and refuses (exit 2), never waved through
        traceback.print_exc()
        print('commit-gate: the check itself failed (see above), so this is refused.', file=sys.stderr)
        sys.exit(2)
    sys.exit(code)
