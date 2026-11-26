"""gitleaks, pinned: the release binary (fetched once, checked against its published SHA-256 on every run) and how each stage runs it.

The configuration is this package's `gitleaks.toml` (gitleaks' own rules plus generic ones), followed by the project's own
`[[rules]]` and `[[allowlists]]` tables, if it gives a file of them.
"""
import hashlib
import io
import platform
import subprocess
import tarfile
import tempfile
import tomllib
import urllib.request
from pathlib import Path

from .checks import message_text, pushed_texts, unpushed

VERSION = '8.30.1'
# (system, machine) -> (release asset, its SHA-256 from gitleaks_8.30.1_checksums.txt).
RELEASES = {
    ('Darwin', 'arm64'): ('gitleaks_8.30.1_darwin_arm64.tar.gz', 'b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5'),
    ('Darwin', 'x86_64'): ('gitleaks_8.30.1_darwin_x64.tar.gz', 'dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709'),
    ('Linux', 'aarch64'): ('gitleaks_8.30.1_linux_arm64.tar.gz', 'e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080'),
    ('Linux', 'x86_64'): ('gitleaks_8.30.1_linux_x64.tar.gz', '551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb'),
}
DOWNLOAD = f'https://github.com/gitleaks/gitleaks/releases/download/v{VERSION}/'
DOWNLOAD_TIMEOUT_SECONDS = 120
CACHE = Path.home() / '.cache' / 'commit-gate'
BASE_CONFIG = Path(__file__).with_name('gitleaks.toml')
PROJECT_TABLES = {'rules', 'allowlists'}
# Flags for every run. Neither `gitleaks:allow` comments nor a .gitleaksignore file may wave a finding through: gitleaks 8.30.1
# reads `--gitleaks-ignore-path` and also one at the top of the scanned tree (cmd/root.go), so a run beside one is refused.
FLAGS = ['--no-banner', '--redact', '--verbose', '--ignore-gitleaks-allow', '--gitleaks-ignore-path=/dev/null']


def binary(directory):
    """The pinned gitleaks for this machine, extracted into `directory` for this run. The release archive is fetched into CACHE
    the first time and checked against its published SHA-256 on every run, so a cached copy changed since is refused too. An
    unlisted platform raises KeyError."""
    asset, sha256 = RELEASES[(platform.system(), platform.machine())]
    archive_path = CACHE / asset
    if not archive_path.exists():
        with urllib.request.urlopen(DOWNLOAD + asset, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            data = response.read()
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        archive_path.write_bytes(data)
    data = archive_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise RuntimeError(f'{archive_path} does not match the published SHA-256 of {asset}; not used (delete it to fetch it again)')
    path = Path(directory) / 'gitleaks'
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        path.write_bytes(archive.extractfile('gitleaks').read())
    path.chmod(0o755)
    return path


def config(project_tables):
    """The text of the configuration: BASE_CONFIG, then the project's file (only `[[rules]]` and `[[allowlists]]` tables)."""
    text = BASE_CONFIG.read_text()
    if project_tables is None:
        return text
    extra = Path(project_tables).read_text()
    unexpected = set(tomllib.loads(extra)) - PROJECT_TABLES
    if unexpected:
        raise ValueError(f'{project_tables} may hold only {sorted(PROJECT_TABLES)} tables, not {sorted(unexpected)}')
    return text + '\n' + extra


# Per stage, the runs: (arguments, text for standard input or None).
RUNS = {
    'pre-commit': lambda root: [(['git', '--pre-commit', '--staged'], None)],
    'commit-msg': lambda root, message_file: [(['stdin'], message_text(root, message_file))],
    # `git log -p` shows no diff for a merge unless asked: first-parent reads what a merge (and its conflict resolution) brings in.
    'pre-push': lambda root, push: [(['git', '--log-opts=' + ' '.join(['--diff-merges=first-parent', *unpushed(root, push)])], None),
                                    (['stdin'], '\n'.join(text for _, text in pushed_texts(root, push)))],
}


def problems(root, stage, project_tables, *args):
    """gitleaks at `stage`; it prints its own findings (redacted). Exit 1 is leaks or an error: either refuses."""
    ignore = Path(root)/'.gitleaksignore'
    if ignore.exists():
        return [f'{ignore} exists, and gitleaks would let what it lists through; remove it']
    found = []
    with tempfile.TemporaryDirectory() as directory:
        merged = Path(directory) / 'gitleaks.toml'
        merged.write_text(config(project_tables))
        program = binary(directory)
        for arguments, text in RUNS[stage](root, *args):
            done = subprocess.run([str(program), *arguments, f'--config={merged}', *FLAGS], cwd=root, input=text, text=True,
                                  check=False)  # the exit code is read below
            if done.returncode != 0:
                found.append(f'gitleaks {arguments[0]} exited {done.returncode}: see its findings above')
    return found
