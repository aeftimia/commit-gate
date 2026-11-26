"""What the commit gate reads, and why it refuses.

Withheld terms: one regular expression per line in an untracked file of the main checkout (so the repository never names
them; linked worktrees use the main checkout's copy). They are looked for in staged files (paths and contents), the commit
message, and at a push in every commit the push may publish (changed files' paths, contents and sizes, the message, the
messages of annotated tags on those commits, chained tags included) and in every pushed ref's names. A file that is binary or
not UTF-8, or a path that is not UTF-8, is refused, since no term could be read in it.

At a push git's own pre-push hook (`commit-gate pre-push`, see `cli.py`) reads git's list of pushed refs and hands all of it
to the hooks in COMMIT_GATE_PUSH: pre-commit (4.7.0) would pass its hooks only the first ref, and would run none for a push
that adds no new commit.
"""
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TERMS = Path('.claude') / 'commit-gate-terms.txt'
PUSH_ENV = 'COMMIT_GATE_PUSH'  # set by `commit-gate pre-push` for the pre-push hooks it runs through pre-commit
GITLINK = '160000'  # a submodule entry: a commit id, with no content of its own in this repository
ZERO_ID = re.compile(r'0+')
SCISSORS = ' ------------------------ >8 ------------------------\n'  # after the comment string; `git commit -v`: the diff follows
DEFAULT_COMMENT = '#'
AUTO_COMMENTS = '#;@!$%^&|:'  # core.commentChar=auto: git picks the first of these that starts no line of the message


def git(root, *args, text=True):
    return subprocess.run(['git', '-C', str(root), '-c', 'core.quotepath=off', *args], check=True, capture_output=True, text=text).stdout


def main_checkout(root):
    """The working tree that holds the repository's own .git, found from it or from any linked worktree of it."""
    return Path(git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()).parent


@dataclass(frozen=True)
class Terms:
    path: Path  # as configured, relative to the main checkout: what findings name
    patterns: list


def withheld_terms(root, terms_file):
    """The patterns in `terms_file` (relative to the main checkout), one per line; '#' lines are comments. Raises when it is
    absent or empty, so every commit is refused until it is there."""
    path = main_checkout(root)/terms_file
    if not path.exists():
        raise FileNotFoundError(f'{path} is not there: it lists, one regular expression per line, what must not be committed. '
                                'It is untracked on purpose. Ask the owner for its contents.')
    patterns = [re.compile(line.strip()) for line in path.read_text().splitlines() if line.strip() and not line.startswith('#')]
    if not patterns:
        raise ValueError(f'{path} lists no patterns')
    return Terms(Path(terms_file), patterns)


def text_problems(where, text, terms):
    return [f'{where}:{number} matches withheld term {index} of {terms.path}'
            for number, line in enumerate(text.splitlines(), 1) for index, pattern in enumerate(terms.patterns, 1) if pattern.search(line)]


def content_problems(path, data, terms):
    """Reasons not to publish this file: its being binary or not UTF-8 (so no term could be found in it), or what its text says."""
    if b'\0' in data:
        return [f'{path} is a binary file; model and build output belong in .gitignore']
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError as error:
        return [f'{path} is not UTF-8 text ({error.reason} at byte {error.start}); treated as a binary file']
    return text_problems(path, text, terms)


def changed_blobs(root, *diff):
    """{(path, blob id)} for each file a `git diff ...` or `git diff-tree ...` command (given without output options) adds or changes.

    A submodule entry has no blob here, only its path: its id is given as None. Paths are read as bytes and decoded with
    surrogateescape, so a name that is not UTF-8 reaches `blob_problems` (which refuses it) instead of crashing the hook."""
    # --ignore-submodules=none: diff.ignoreSubmodules=all would otherwise hide submodule entries, and their paths.
    out = git(root, *diff, '--raw', '-z', '--no-renames', '--diff-filter=ACMT', '--ignore-submodules=none', text=False)
    fields = out.split(b'\0')
    blobs = set()
    for meta, path in zip(fields[0::2], fields[1::2], strict=False):  # `-z` output ends in a NUL: one empty field is left over
        _, new_mode, _, new_id, _ = meta.decode('ascii').lstrip(':').split(' ')
        blobs.add((path.decode('utf-8', 'surrogateescape'), None if new_mode == GITLINK else new_id))
    return blobs


def by_path(blobs):
    """`changed_blobs` entries in path order (a submodule's id is None, which does not compare with a blob id)."""
    return sorted(blobs, key=lambda entry: (entry[0], str(entry[1])))


def path_problems(path, terms):
    shown = path.encode('utf-8', 'surrogateescape').decode('utf-8', 'backslashreplace')
    if shown != path:
        return [f'the path {shown} is not UTF-8, so no term could be read in it']
    return text_problems(f'the path {path}', path, terms)


def blob_problems(root, blobs, terms):
    """Each file's path and contents (a submodule's path only)."""
    contents = {blob: git(root, 'cat-file', 'blob', blob, text=False) for _, blob in blobs if blob is not None}
    return [problem for path, blob in by_path(blobs)
            for problem in path_problems(path, terms) + ([] if blob is None else content_problems(path, contents[blob], terms))]


def comment_strings(root):
    """What may start a comment line in this repository's commit messages: core.commentString, else core.commentChar (`auto`
    standing for any of git's candidates), else '#'. `git config --get` exits 1 for a setting that is not there."""
    for key in ('core.commentString', 'core.commentChar'):
        found = subprocess.run(['git', '-C', str(root), 'config', '--get', key], capture_output=True, text=True, check=False)  # exit code read below
        if found.returncode not in (0, 1):
            raise RuntimeError(f'git config --get {key} failed: {found.stderr.strip()}')
        if found.returncode == 0:
            value = found.stdout.rstrip('\n')
            return list(AUTO_COMMENTS) if value == 'auto' else [value]
    return [DEFAULT_COMMENT]


def message_text(root, message_file):
    """The message as git will record it. `git commit -v` in the editor writes a scissors line, a comment line (its warning, in
    any language) and the diff, and cuts there; that is the only cut made here. With -m or -F git keeps a scissors line, so it is
    read through; with `-v -m`, commit.verbose or --cleanup=scissors git cuts at a bare scissors line too, and the text after it
    is read anyway (more than is recorded, never less). Comment lines are dropped, as git's default cleanup for an editor commit
    drops them (its status block names untracked files, which are not committed). With -m or -F git keeps them, so a comment
    line there, or a scissors line followed by one, hides that text from this check; the pre-push hooks read the recorded
    message whole."""
    text = Path(message_file).read_text()
    comments = comment_strings(root)
    cuts = [found.start() for comment in comments for found in [re.search(f'^{re.escape(comment + SCISSORS + comment)}', text, re.M)] if found]
    kept = text[:min(cuts)] if cuts else text
    return ''.join(line for line in kept.splitlines(keepends=True) if not line.startswith(tuple(comments)))


@dataclass(frozen=True)
class Push:
    """What git told its pre-push hook: the destination and, per pushed ref, (local ref, local object, remote ref, remote object)."""
    remote: str
    updates: list

    @classmethod
    def from_git(cls, remote, stdin):
        return cls(remote, [line.rsplit(' ', 3) for line in stdin.splitlines()])

    @classmethod
    def from_env(cls):
        if PUSH_ENV not in os.environ:
            raise RuntimeError(f'{PUSH_ENV} is not set: the pre-push hooks run only through git\'s pre-push hook `commit-gate pre-push` '
                               '(install it with `commit-gate install-pre-push`), which reads every pushed ref')
        given = json.loads(os.environ[PUSH_ENV])
        return cls(given['remote'], given['updates'])

    def to_env(self):
        return json.dumps({'remote': self.remote, 'updates': self.updates})

    @property
    def objects(self):
        """The pushed objects; deleting a remote ref publishes nothing."""
        return [local_id for _, local_id, _, _ in self.updates if not ZERO_ID.fullmatch(local_id)]

    @property
    def ref_names(self):
        return [name for local_ref, local_id, remote_ref, _ in self.updates if not ZERO_ID.fullmatch(local_id) for name in (local_ref, remote_ref)]


def tracks_push_target(root, remote):
    """Whether `remote`'s tracking branches show what its push target has: it is a configured remote whose push URL is the URL
    it is fetched from. A remote given as a URL is not configured, and one with a separate `pushurl` pushes somewhere its
    tracking branches were never read from."""
    if remote not in git(root, 'remote').split():
        return False
    return git(root, 'remote', 'get-url', '--push', '--all', remote).split() == git(root, 'remote', 'get-url', '--all', remote).split()


def unpushed(root, push):
    """`git rev-list`/`git log` arguments for every commit a push may publish: whatever a pushed object, any local branch, tag or
    HEAD, or any remote's tracking branch (`git push origin mirror/feat:feat`) reaches that the destination's own tracking
    branches did not have when last fetched. More than the push adds (another unpushed branch too), never less. When those
    tracking branches do not show the push target (`tracks_push_target`), or the remote was never fetched, all history is read."""
    exclude = ['--not', f'--remotes={push.remote}'] if tracks_push_target(root, push.remote) else []
    return ['--branches', '--tags', 'HEAD', '--remotes', *push.objects, *exclude]


def pushed_commits(root, push):
    return git(root, 'rev-list', *unpushed(root, push)).split()


def tag_chain(root, sha):
    """(the tag objects from `sha` down, the first object that is not a tag: a commit, tree or blob). A tag may point at another tag."""
    chain = []
    while git(root, 'cat-file', '-t', sha).strip() == 'tag':
        chain.append(sha)
        sha = git(root, 'cat-file', 'tag', sha).split('\n', 1)[0].removeprefix('object ')  # a tag object's first line names its target
    return chain, sha


def pushed_texts(root, push):
    """[(where, text)]: the message of each commit a push may publish, of every tag in the chain of each annotated tag on one of
    those commits or pushed itself, and each pushed ref's local and remote names."""
    commits = pushed_commits(root, push)
    texts = [(f'the message of commit {commit[:9]}', git(root, 'show', '-s', '--format=%B', commit)) for commit in commits]
    tag_refs = git(root, 'for-each-ref', 'refs/tags', '--format=%(objecttype) %(objectname)').split('\n')
    chains = [tag_chain(root, line.split(' ')[1]) for line in tag_refs if line.startswith('tag ')]
    on_pushed = [chain for chain, target in chains if target in set(commits)]  # a tag on a tree or blob tags no commit
    tags = {tag for chain in on_pushed + [tag_chain(root, sha)[0] for sha in push.objects] for tag in chain}
    # A tag object is its header lines, a blank line, then the message (with any signature); `git mktag` allows no message at all.
    texts += [(f'the message of tag {tag[:9]}', git(root, 'cat-file', 'tag', tag).partition('\n\n')[2]) for tag in sorted(tags)]
    return texts + [(f'the ref name {name}', name) for name in push.ref_names]


def push_problems(root, push):
    """Reasons a push cannot be read, so is refused before anything else (`commit-gate pre-push`, and both pre-push hooks)."""
    problems = []
    for local_ref, local_id, _, _ in push.updates:
        if not ZERO_ID.fullmatch(local_id):
            kind = git(root, 'cat-file', '-t', local_id + '^{}').strip()
            if kind != 'commit':
                problems.append(f'{local_ref} points at a {kind}, not a commit, which no hook reads; push it as part of a commit')
    if re.search(r'\s', push.remote):  # gitleaks splits --log-opts on spaces (sources/git.go)
        problems.append(f'the destination {push.remote!r} has white space in it; add it as a named remote and push to that')
    nested = [name for name in git(root, 'remote').split() if name.startswith(push.remote + '/')]
    if nested:  # --remotes=<remote> would also take those remotes' branches as already published
        problems.append(f'remote {push.remote} has remotes named under it ({", ".join(nested)}), so what it has cannot be told apart; rename them')
    return problems


def staged_terms(root, terms):
    """pre-commit: the files as staged in the index this commit is made from (git passes a temporary one for `commit -a` and `commit <path>`)."""
    return blob_problems(root, changed_blobs(root, 'diff', '--cached'), terms)


def message_terms(root, terms, message_file):
    return text_problems('the commit message', message_text(root, message_file), terms)


def pushed_terms(root, terms, push, max_kb):
    """pre-push: every commit a push may publish (`unpushed`), its changed files' paths, contents and sizes (over `max_kb` is
    refused: check-added-large-files sees only the working tree), and the texts of `pushed_texts`."""
    blobs = set()
    for commit in pushed_commits(root, push):
        blobs |= changed_blobs(root, 'diff-tree', '-r', '--no-commit-id', '--root', '--diff-merges=first-parent', commit)
    sizes = [(path, int(git(root, 'cat-file', '-s', blob))) for path, blob in by_path(blobs) if blob is not None]
    too_big = [f'{path} is {size//1024} KB in a pushed commit, over the {max_kb} KB limit; add an ignore rule for it'
               for path, size in sizes if size > max_kb*1024]
    texts = [problem for where, text in pushed_texts(root, push) for problem in text_problems(where, text, terms)]
    return too_big + blob_problems(root, blobs, terms) + texts
