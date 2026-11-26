# commit-gate

[pre-commit](https://pre-commit.com) hooks that keep withheld terms and secrets out of what git publishes. There is also a
git pre-push hook that shows the hooks every pushed ref.

- **Withheld terms**: regular expressions, one per line, in an untracked file of the main checkout. The default is
  `.claude/commit-gate-terms.txt`, set with `--terms-file`; linked worktrees use the main checkout's copy. The repository
  never names them. With no terms file, every commit and push is refused.
- **Secrets**: [gitleaks](https://github.com/gitleaks/gitleaks) 8.30.1. The release archive is fetched once into
  `~/.cache/commit-gate` and checked against its published SHA-256 on every run. The rules are gitleaks' own plus a few generic ones
  (`src/commit_gate/gitleaks.toml`). A project adds its own `[[rules]]` and `[[allowlists]]` with `--config`.
  `gitleaks:allow` comments are ignored, and a `.gitleaksignore` at the top of the checkout refuses the run.

## What is read

| stage | withheld terms (`withheld-terms*`) | gitleaks (`gitleaks*`) |
|---|---|---|
| pre-commit | paths (submodule entries included) and contents of the staged files | the staged changes |
| commit-msg | the message, cut only where `git commit -v` cuts it, in the configured comment string | the same message |
| pre-push | see below | the same commits' patches, their messages, tag messages and ref names |

At pre-commit, a binary or non-UTF-8 file and a path that is not UTF-8 are refused, since no term could be read in them.

At a push, the terms hook reads every commit that any of these reaches and the destination remote's tracking branches did
not have when last fetched:

- a pushed object, a local branch or tag, HEAD, or another remote's tracking branch.

For each of those commits it reads its changed files (paths, contents, and sizes over `--max-kb`) and its message. It also
reads the messages of every annotated tag on those commits or pushed itself, chained tags included, and every pushed ref's
local and remote names. That is more than a push adds, never less: another unpushed branch that carries a finding holds
the push back.

`commit-gate pre-push` refuses some pushes outright, because nothing could read them:

- a pushed ref whose object is a tree or blob;
- a destination with white space in it (push through a named remote);
- a remote with others configured under its name (`origin/x`).

## Install

In the project's `.pre-commit-config.yaml`:

```yaml
default_install_hook_types: [pre-commit, commit-msg]  # pre-push: `commit-gate install-pre-push`
repos:
  - repo: https://github.com/aeftimia/commit-gate
    rev: <commit SHA of the release tag>  # v0.1.1
    hooks:
      - id: withheld-terms
      - id: withheld-terms-message
      - id: withheld-terms-push
        args: [--max-kb, "15000"]
      - id: gitleaks
      - id: gitleaks-message
      - id: gitleaks-push
```

Pin the commit SHA rather than the tag (`git ls-remote https://github.com/aeftimia/commit-gate refs/tags/v0.1.1^{}` gives it), so a moved
tag cannot change what runs; pre-commit accepts a SHA as `rev` and the comment keeps the tag readable. Pass `args: [--config, .gitleaks.toml]`
to the gitleaks hooks if you add your own tables. Then, once per clone, from the
main checkout, in an environment that has commit-gate (it brings pre-commit 4.7.0):

```bash
pip install 'commit-gate @ git+https://github.com/aeftimia/commit-gate@<the same commit SHA>'
pre-commit install
commit-gate install-pre-push
```

`commit-gate install-pre-push` writes git's pre-push hook, in place of pre-commit's own. It reads git's list of pushed refs,
refuses what nothing could read, and runs pre-commit's pre-push stage with every pushed ref handed to the hooks. pre-commit's
own pre-push hook passes hooks only the first ref, and runs none for a push that adds no new commit. The pre-push hooks
refuse to run without it. `core.hooksPath` must be unset (pre-commit requires that too).

## Gaps

- `git commit --no-verify` and `SKIP=<hook id>` skip the commit hooks, but the pre-push hooks still read what was committed
  that way. `git push --no-verify` skips everything.
- The commit-msg check drops comment lines, as git does for an editor commit (whose status block names untracked files).
  With `-m` or `-F`, git keeps them, so a comment line there, or a scissors line followed by one, is not read at commit
  time. The pre-push hooks read the recorded message whole.
- `SKIP=<hook id>` skips that hook. The push hooks have their own ids (`withheld-terms-push`, `gitleaks-push`), so skipping
  a commit hook leaves the push read.
- With `git commit -v -m`, `commit.verbose` or `--cleanup=scissors`, git also cuts at a bare scissors line. The text after it
  is still read, which reads more than is recorded.
- A push reads all history when the destination's tracking branches cannot say what it has: a remote never fetched, a URL,
  or a remote whose push URL differs from the URL it is fetched from (`remote.<name>.pushurl`).
- A term is matched line by line. A term split across lines, or encoded (base64 and the like), is not found by the terms
  hook. gitleaks decodes some encodings.
- gitleaks finds what its rules describe. Its own filters drop some low-entropy strings.
- commit-gate pins pre-commit 4.7.0 and gitleaks 8.30.1, but not the packages pre-commit itself depends on: pip resolves
  those when pre-commit builds the hook environment.
- Only what git pushes is read. Bundles, patches mailed out, or files uploaded another way are outside its reach.

## Development

```bash
uv venv && uv pip install -e '.[dev]' && .venv/bin/python -m pytest -q
```

The tests drive real `git commit` and `git push` (through real pre-commit) in temporary repositories, with gitleaks
replaced by a stub. Lint (ruff, and shellcheck on the written pre-push hook) runs inside the suite.
