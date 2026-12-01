#!/usr/bin/env python3
"""Carry out a housekeeping plan written by scan.py.

  apply.py --plan FILE [--only KEY,KEY] [--include KEY,KEY] [--skip-fast-forward]
           [--dry-run]

Acts on every "safe" item, or only on the keys in --only. --include adds
"needs_look" items the user approved one by one. Items in "keep" are never
touched. A key is a branch name, or a worktree path for a detached worktree.

Each item is checked again before anything happens: the branch must still
point at the commit the scan saw, and the worktree must be no dirtier than it
was. Anything that changed is skipped and reported. Nothing is forced: worktrees
go with `git worktree remove` (no --force), and a remote branch is deleted with
a lease on the commit the scan saw.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hk_common import git, git_out, worktree_state, worktree_blockers  # noqa: E402


def keys(s):
    return {k.strip() for k in (s or "").split(",") if k.strip()}


def apply_repo(r, only, include, args, log):
    main = r["repo"]
    removed_paths = []
    for item in r["items"]:
        key = item["key"]
        if item["bucket"] == "keep":
            continue
        if item["bucket"] == "needs_look" and key not in include:
            continue
        if only and key not in only and key not in include:
            continue

        def rec(action, result, detail=""):
            log.append({"repo": r["name"], "item": key, "action": action, "result": result, "detail": detail})

        ok = True
        wt = item.get("worktree")
        if "remove_worktree" in item["actions"] or "prune_worktree" in item["actions"]:
            path = wt["path"]
            state = worktree_state(path, main, r.get("disposable", []))
            if state.get("missing"):
                if not args.dry_run:
                    git(main, "worktree", "prune")
                rec("prune worktree record", "done" if not args.dry_run else "would do", path)
                removed_paths.append(path)
            else:
                head = git_out(path, "rev-parse", "HEAD")
                before = len(worktree_blockers(wt.get("state") or {}))
                now = worktree_blockers(state)
                if head != wt["head"]:
                    rec("remove worktree", "skipped", "HEAD moved since the scan (%s -> %s)" % (wt["head"][:7], (head or "?")[:7]))
                    ok = False
                elif len(now) > before or (now and item["bucket"] == "safe"):
                    rec("remove worktree", "skipped", "changed since the scan: " + "; ".join(now))
                    ok = False
                elif args.dry_run:
                    rec("remove worktree", "would do", path)
                    removed_paths.append(path)
                else:
                    res = git(main, "worktree", "remove", path)
                    if res.returncode == 0:
                        rec("remove worktree", "done", path)
                        removed_paths.append(path)
                    else:
                        rec("remove worktree", "failed", res.stderr.strip())
                        ok = False
        if not ok:
            rec("delete branch", "skipped", "worktree was not removed")
            continue

        branch = item.get("branch")
        if branch and "delete_local" in item["actions"]:
            cur = git_out(main, "rev-parse", "--verify", "-q", "refs/heads/" + branch)
            if cur is None:
                rec("delete local branch", "skipped", "already gone")
            elif cur != item["local_sha"]:
                rec("delete local branch", "skipped", "moved since the scan (%s -> %s)" % (item["local_sha"][:7], cur[:7]))
                ok = False
            elif args.dry_run:
                rec("delete local branch", "would do", cur[:7])
            else:
                res = git(main, "branch", "-d", branch)
                how = "-d"
                if res.returncode != 0:
                    # Squash-merged branches are never "merged" to git; the scan
                    # proved this tip against the merged PR head instead.
                    res = git(main, "branch", "-D", branch)
                    how = ("-D (approved individually)" if item["bucket"] == "needs_look"
                           else "-D (tip proved against the merged PR)")
                if res.returncode == 0:
                    rec("delete local branch", "done", "%s with %s" % (cur[:7], how))
                else:
                    rec("delete local branch", "failed", res.stderr.strip())
                    ok = False

        if branch and ok and "delete_remote" in item["actions"]:
            sha = item["remote_sha"]
            if args.dry_run:
                rec("delete remote branch", "would do", "origin/%s %s" % (branch, sha[:7]))
            else:
                res = git(main, "push", "--force-with-lease=refs/heads/%s:%s" % (branch, sha),
                          "origin", ":refs/heads/" + branch, timeout=180)
                if res.returncode == 0:
                    rec("delete remote branch", "done", "origin/%s %s" % (branch, sha[:7]))
                elif "remote ref does not exist" in res.stderr:
                    rec("delete remote branch", "skipped", "already gone on origin")
                else:
                    rec("delete remote branch", "failed", res.stderr.strip()[-300:])

    if removed_paths and r.get("launch_json"):
        clean_launch(r, removed_paths, args, log)
    if not args.dry_run:
        git(main, "worktree", "prune")

    mc = r["main_checkout"]
    if mc["will_fast_forward"] and not args.skip_fast_forward:
        branch = git_out(main, "symbolic-ref", "--short", "-q", "HEAD")
        dirty = bool(git_out(main, "status", "--porcelain", "--untracked-files=no"))
        if branch != r["default"] or dirty:
            log.append({"repo": r["name"], "item": main, "action": "fast-forward", "result": "skipped",
                        "detail": "main checkout changed since the scan"})
        elif args.dry_run:
            log.append({"repo": r["name"], "item": main, "action": "fast-forward", "result": "would do", "detail": r["base"]})
        else:
            res = git(main, "merge", "--ff-only", "--quiet", r["base"])
            log.append({"repo": r["name"], "item": main, "action": "fast-forward",
                        "result": "done" if res.returncode == 0 else "failed",
                        "detail": (git_out(main, "rev-parse", "--short", "HEAD") or "") if res.returncode == 0 else res.stderr.strip()})


def clean_launch(r, removed_paths, args, log):
    path, main = r["launch_json"], r["repo"]
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        log.append({"repo": r["name"], "item": path, "action": "clean launch.json", "result": "skipped", "detail": str(e)})
        return
    keep, dropped = [], []
    for cfg in data.get("configurations", []):
        blob = json.dumps(cfg)
        hit = any(p in blob or (not os.path.relpath(p, main).startswith("..") and os.path.relpath(p, main) in blob)
                  for p in removed_paths)
        (dropped if hit else keep).append(cfg)
    if not dropped:
        return
    names = ", ".join(c.get("name", "?") for c in dropped)
    if args.dry_run:
        log.append({"repo": r["name"], "item": path, "action": "remove launch.json entries", "result": "would do", "detail": names})
        return
    data["configurations"] = keep
    with open(path, "w") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    log.append({"repo": r["name"], "item": path, "action": "remove launch.json entries", "result": "done", "detail": names})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--only", help="comma-separated keys: act on these safe items only")
    ap.add_argument("--include", help="comma-separated needs_look keys the user approved individually")
    ap.add_argument("--skip-fast-forward", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    with open(args.plan) as f:
        plan = json.load(f)
    log = []
    for r in plan["repos"]:
        if "error" not in r:
            apply_repo(r, keys(args.only), keys(args.include), args, log)

    print("| Repo | Item | Action | Result | Detail |\n|---|---|---|---|---|")
    for e in log:
        e["item"] = os.path.basename(e["item"].rstrip("/")) if "/" in e["item"] and e["item"].startswith("/") else e["item"]
        e["detail"] = e["detail"].replace(os.path.expanduser("~"), "~")
        print("| %s | %s | %s | %s | %s |" % (e["repo"], e["item"], e["action"], e["result"], e["detail"].replace("|", "/").replace("\n", " ")))
    if not log:
        print("| - | - | nothing to do | - | - |")
    failed = [e for e in log if e["result"] == "failed"]
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
