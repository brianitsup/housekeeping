---
name: housekeeping
description: Clean up after merged work. Finds merged branches, worktrees and remote branches (squash-merge aware), reports them as Safe / Needs a look / Keep, and removes the Safe ones after one approval. Use when the user asks to clean up, tidy, prune or do housekeeping after an issue, PR or wave of PRs is merged, or mentions leftover or stale worktrees and branches.
---

# Housekeeping

Removes what merged work leaves behind: worktrees, local branches, remote branches, the Code sessions that own app-made worktrees, and `.claude/launch.json` entries that point at removed worktrees. It also lists, read-only, the issues that are still open although their work is merged.

The whole skill rests on **proof**: a branch is removable only when its tip is provably in merged work. Most PRs here are squash-merged, so git's own "merged" check (`git branch --merged`, `git branch -d`) misses them. The proof is the branch tip equal to, or behind, the head commit of a merged PR (GitHub keeps that commit as `refs/pull/N/head` after the branch is gone), or the tip being contained in the default branch. `scripts/scan.py` does this check. Do not reason it out by hand.

Scope comes from the request: the current repository by default; `#123` limits it to one issue or PR; `all` sweeps several repositories (use the project folders you know of from this session, and ask if there are none).

## 1. Scan (read-only)

```bash
python3 <skill-dir>/scripts/scan.py --repo <path> [--repo <path> ...] [--issue N] \
  --cwd "$PWD" --plan-out <scratch-dir>/housekeeping-plan.json
```

`--cwd` keeps this session's own worktree out of the plan. The scan runs `git fetch --prune` and calls `gh`. If either fails (offline, rate limited), the report says so and proof falls back to containment in the default branch, so fewer items come out Safe. Tell the user rather than guessing.

Done when the plan file exists and you have read the whole report.

## 2. Match Code sessions

Skip this step when no session tools (`list_sessions`, `archive_session`) are available. In that case, leave Safe items whose worktree is under `.claude/worktrees/` (app-made) alone and say so: their owner cannot be checked.

Otherwise list sessions and match each Safe item to a session by worktree path or branch. A matched session goes into the approval as "archive session <title>". Archiving is reversible, and it removes the session's worktree the app's own way. A session that is running, pinned or open on screen moves its item to Needs a look. An app-made worktree that no session owns (subagent worktrees named `agent-…`, for example) is removed directly.

## 3. Report and ask once

Show the scan's report as it is: the Safe table, the Needs a look table, the Keep summary, the main checkout line and the open-issues list. Add the sessions to archive. Then ask **one** question that covers the whole Safe set, including every remote branch it deletes on origin. The yes is for exactly what the tables list.

Needs a look items stay out of that yes. The user decides on each by name, and any that are approved go to `--include` in step 4. One group is the exception: items held back only by ignored files (a local dev database, a copied config). Ask once whether those paths are throwaway in this repository. If they are, append each path as a glob line (e.g. `data/`) to `$(git rev-parse --git-common-dir)/info/housekeeping-disposable`, re-run the scan, and treat the items it now marks Safe as approved by that answer. The file is local to the clone and never committed, so the decision holds for later runs.

If the user's request already approved removing what is safe ("clean up everything that's merged"), show the report and go straight to step 4 without asking again.

## 4. Apply

Archive the approved sessions first, then run:

```bash
python3 <skill-dir>/scripts/apply.py --plan <plan> [--only KEY,...] [--include KEY,...]
```

A key is a branch name, or a worktree path for a detached worktree. `apply.py` checks every item again before it acts, and skips (and reports) anything that moved since the scan. It removes worktrees without `--force`, tries `git branch -d` before `-D`, deletes remote branches with a lease on the scanned commit, prunes worktree records, drops matching `launch.json` entries, and fast-forwards the main checkout only if it is on the default branch and clean.

If you want a different set, re-run the scan or pass `--only` / `--include`. Moving items between buckets by editing the plan would bypass the proof. Branches the plan does not list are left alone: no `git clean`, `git reset` or manual `rm`.

## 5. Verify and report

Re-run the scan and compare. Report in three parts:

- **Removed**: the `apply.py` table, condensed (counts per action, plus anything skipped or failed and why).
- **Left**: what remains in Needs a look and Keep, one line each with the reason.
- **Open issues with merged work**: listed only. Closing them takes evidence and the user's yes, which is a separate step. Offer it as a follow-up.

Then record the outcome wherever the user's own instructions say durable work is recorded (a decisions log, a project file): one line on what was removed and what was deliberately kept.
