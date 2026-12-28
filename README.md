# Worktree Parity

Check whether a new coding-agent worktree actually received the ignored fixtures and local configuration listed in `.worktreeinclude`. A successful setup hook can still leave a checkout with missing, truncated or stale inputs.

## Try it

Requires Git 2.31+ and Python 3.11+. Install the wheel from the GitHub release:

```sh
python -m pip install https://github.com/zhaizhoux/worktree-parity/releases/download/v0.1.0/worktree_parity-0.1.0-py3-none-any.whl
```

Run `worktree-parity demo` (or `python -m worktree_parity demo`). The demo creates two temporary linked Git worktrees, changes two fixtures, runs the checker, and cleans up.

```text
1/3 files match (content check)
  missing  "fixtures/absent.dat"
  content  "fixtures/changed.dat"
Demo verified both intentional differences.
```

## Check your worktree

From the checkout containing the original local files, point the command at the linked worktree created by your agent:

```sh
worktree-parity check ../agent-checkout
```

By default the check streams equal-sized files in 1 MiB chunks and compares their bytes. A same-length replacement shows up as `content`. Paths are relative to the checkout; file contents stay out of the report. To use this as a setup check from any directory:

```sh
worktree-parity check ../agent-checkout --source ../original --json
```

| Exit | Meaning for `check` |
| --- | --- |
| 0 | All selected regular files matched in the requested mode. |
| 1 | At least one file is missing, differs or has the wrong type. |
| 2 | The check could not establish a baseline, for example because no regular files matched or the paths belong to different repositories. |

For very large caches, `--quick` checks presence, type and size. To list the expected files largest first and estimate logical bytes for four new worktrees:

```sh
worktree-parity plan --copies 4
```

## How selection works

Git produces two NUL-delimited path lists from the source checkout: untracked files matching the root `.worktreeinclude` as gitignore-style patterns, and untracked files ignored by the normal Git rules. Their intersection defines the baseline. Only regular source files are compared. Links and other special entries reported by Git are listed as skipped. A link encountered at a target path or in its parent chain counts as a discrepancy.

Run after setup finishes and while both checkouts are idle. This verifies the files you declared; clients can apply their own traversal limits, implicit additions, or custom copy hooks. Extra target files are outside the comparison. The plan reports logical lengths; sparse files, hard links and filesystem clones affect physical disk use. Large ignored directory trees can take time to enumerate.

The checker uses Python's standard library and the local Git executable. The `check` and `plan` commands only inspect existing checkouts. For background on the manifest, see the [Claude Code worktree guide](https://code.claude.com/docs/en/worktrees#copy-gitignored-files-into-worktrees) and the [Codex worktree guide](https://learn.chatgpt.com/docs/environments/git-worktrees).

## Development

```sh
python -m unittest discover -s tests -v
ruff check .
ruff format --check .
python -m build
```
