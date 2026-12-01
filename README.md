# housekeeping

An agent skill (Claude Code, Codex CLI, Cursor, opencode and others) that cleans up after merged work: worktrees, local branches, remote branches, the Code sessions that own app-made worktrees, and `.claude/launch.json` entries that point at removed worktrees.

- Proves each branch is merged before touching it, including squash merges, by matching the branch tip against the merged PR's head commit (`gh pr list`).
- Reports everything as **Safe**, **Needs a look** or **Keep**, and removes the Safe set after one approval.
- Never forces: worktrees go with `git worktree remove`, remote branches are deleted with a lease on the scanned commit, and every item is re-checked just before it is removed.
- Lists issues that are still open although their work is merged, without closing them.

Requires `git`, Python 3 (standard library only) and, for PR data, the GitHub CLI `gh`.

## Install

```bash
git clone https://github.com/brianitsup/housekeeping ~/my-skills/housekeeping
ln -s ../../my-skills/housekeeping ~/.claude/skills/housekeeping
ln -s ../../my-skills/housekeeping ~/.agents/skills/housekeeping
```

## Scripts

- `scripts/scan.py`: read-only scan; prints the report and writes a JSON plan. `--help` for options.
- `scripts/apply.py`: carries out a plan. `--dry-run` shows what it would do.

Ignored paths that are throwaway in one repository (a local dev database, say) can be listed, one glob per line, in `.git/info/housekeeping-disposable`. That file is local to the clone and never committed.

## Tests

`evals/` holds three test cases over a generated fixture repository (`evals/fixture/make-fixture.sh`), in the layout `claude plugin eval` reads.
