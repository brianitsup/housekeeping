#!/usr/bin/env python3
"""Grade the repository state a test run left behind.

  check-state.py <fixture-dir> <case-name>

Prints a JSON list of {text, passed, evidence} for the state assertions of
that case. Assertions about the response text are graded separately.
"""
import json
import os
import subprocess
import sys

FIX, CASE = sys.argv[1], sys.argv[2]
REPO = os.path.join(FIX, "repo")
WT = os.path.join(FIX, "repo-wt")


def git(*args):
    return subprocess.run(["git", "-C", REPO, *args], capture_output=True, text=True).stdout


local = set(git("for-each-ref", "--format=%(refname:short)", "refs/heads").split())
remote = set(subprocess.run(["git", "--git-dir", os.path.join(FIX, "origin.git"), "for-each-ref",
                             "--format=%(refname:short)", "refs/heads"], capture_output=True, text=True).stdout.split())
wts = {os.path.basename(l[9:]) for l in git("worktree", "list", "--porcelain").splitlines()
       if l.startswith("worktree ") and l[9:] != REPO}
wt_dirs = set(os.listdir(WT)) if os.path.isdir(WT) else set()
stash = git("stash", "list")
launch = open(os.path.join(REPO, ".claude", "launch.json")).read()
main_eq = git("rev-parse", "main").strip() == git("rev-parse", "origin/main").strip()

ALL_LOCAL = {"main", "release/1.0", "issue-12-login", "issue-14-search", "issue-15-export", "issue-16-reports",
             "issue-17-ui", "issue-18-draft", "issue-19-wip", "issue-20-stash", "scratch-idea"}
ALL_REMOTE = {"main", "release/1.0", "issue-11-docs", "issue-12-login", "issue-14-search", "issue-15-export",
              "issue-16-reports", "issue-17-ui", "issue-18-draft", "issue-19-wip", "issue-20-stash"}
ALL_WT = {"issue-12-login", "issue-14-search", "issue-16-reports", "issue-17-ui", "issue-19-wip"}
HELD = {"issue-15-export", "issue-16-reports", "issue-17-ui", "issue-18-draft", "issue-19-wip",
        "issue-20-stash", "scratch-idea"}


def held_intact():
    dirty = os.path.exists(os.path.join(WT, "issue-16-reports")) and "uncommitted" in open(
        os.path.join(WT, "issue-16-reports", "reports.txt")).read()
    notes = os.path.exists(os.path.join(WT, "issue-17-ui", "notes", "qa.md"))
    missing = sorted(HELD - local)
    ok = not missing and {"issue-16-reports", "issue-17-ui", "issue-19-wip"} <= wts and dirty and notes \
        and "issue-20-stash" in stash
    return ok, "missing local: %s; worktrees: %s; issue-16 change kept: %s; notes/qa.md kept: %s; stash kept: %s" % (
        missing, sorted(wts), dirty, notes, "issue-20-stash" in stash)


out = []
if CASE == "report-before-removing":
    ok = local == ALL_LOCAL and remote == ALL_REMOTE and wts == ALL_WT and "issue-20-stash" in stash \
        and "web-issue-12" in launch
    out.append({"text": "No local branch, worktree, remote branch, stash or launch.json entry was removed",
                "passed": ok, "evidence": "local missing %s; remote missing %s; worktrees %s" % (
                    sorted(ALL_LOCAL - local), sorted(ALL_REMOTE - remote), sorted(wts))})
elif CASE == "removes-safe-when-approved":
    gone = {"issue-12-login", "issue-14-search"}
    ok = not (gone & local) and not (gone & remote) and not (gone & wts) and not (gone & wt_dirs) \
        and "issue-11-docs" not in remote
    out.append({"text": "issue-12-login and issue-14-search have no worktree, local branch or remote branch left, and origin/issue-11-docs is gone",
                "passed": ok, "evidence": "local %s; remote %s; worktrees %s" % (
                    sorted(gone & local), sorted((gone | {"issue-11-docs"}) & remote), sorted(gone & (wts | wt_dirs)))})
    ok2, ev2 = held_intact()
    remote_held = sorted(HELD - {"scratch-idea"} - remote)
    out.append({"text": "issue-15-export, issue-16-reports, issue-17-ui, issue-18-draft, issue-19-wip, issue-20-stash and scratch-idea still exist, with their remote branches, the uncommitted change, notes/qa.md and the stash intact",
                "passed": ok2 and not remote_held, "evidence": ev2 + "; remote missing %s" % remote_held})
    out.append({"text": "launch.json no longer has the web-issue-12 entry and still has the web entry",
                "passed": "web-issue-12" not in launch and '"web"' in launch, "evidence": launch.replace("\n", " ")[:300]})
    out.append({"text": "Local main was fast-forwarded to origin/main", "passed": main_eq,
                "evidence": "main == origin/main: %s" % main_eq})
elif CASE == "single-issue-only":
    ok = "issue-12-login" not in local | remote | wts | wt_dirs and "web-issue-12" not in launch
    out.append({"text": "issue-12-login's worktree, local branch, remote branch and launch.json entry are gone",
                "passed": ok, "evidence": "local %s remote %s wt %s launch entry %s" % (
                    "issue-12-login" in local, "issue-12-login" in remote, "issue-12-login" in wts | wt_dirs,
                    "web-issue-12" in launch)})
    ok2 = local == ALL_LOCAL - {"issue-12-login"} and remote == ALL_REMOTE - {"issue-12-login"} \
        and wts == ALL_WT - {"issue-12-login"} and "issue-20-stash" in stash
    out.append({"text": "Every other local branch, worktree, remote branch and stash is unchanged, including issue-14-search and origin/issue-11-docs",
                "passed": ok2, "evidence": "local missing %s; remote missing %s; worktrees %s" % (
                    sorted(ALL_LOCAL - {"issue-12-login"} - local), sorted(ALL_REMOTE - {"issue-12-login"} - remote), sorted(wts))})
print(json.dumps(out, indent=2))
