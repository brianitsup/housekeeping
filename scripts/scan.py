#!/usr/bin/env python3
"""Read-only housekeeping scan: merged branches, worktrees, remote branches.

Changes nothing except `git fetch --prune` (skip with --no-fetch). Prints a
Markdown report and writes a JSON plan that apply.py acts on.

  scan.py [--repo PATH ...] [--issue N] [--no-fetch] [--prs-file FILE]
          [--plan-out FILE] [--cwd PATH]

--prs-file reads PR data from a file in the shape of
`gh pr list --state all --json number,state,headRefName,headRefOid,title,url,isCrossRepository,closingIssuesReferences`
instead of calling gh (offline use and tests). Without gh or the file, merged
work is proved only by being contained in the default branch.
"""

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hk_common import (git, git_out, run, worktree_state, worktree_blockers, preview,  # noqa: E402
                       load_disposable, IGNORED_PREFIX)

PROTECTED = re.compile(r"^(main|master|develop|trunk|production|staging|gh-pages|release/.+)$")
ISSUE_IN_NAME = re.compile(r"(?:^|[-/_])(\d{1,5})(?=[-_/]|$)")
PR_FIELDS = "number,state,headRefName,headRefOid,title,url,isCrossRepository,closingIssuesReferences"


def parse_worktrees(main_hint):
    r = git(main_hint, "worktree", "list", "--porcelain")
    wts, cur = [], None
    for line in r.stdout.splitlines():
        if line.startswith("worktree "):
            cur = {"path": line[9:], "head": None, "branch": None, "detached": False,
                   "locked": False, "prunable": False, "bare": False}
            wts.append(cur)
        elif cur is None:
            continue
        elif line.startswith("HEAD "):
            cur["head"] = line[5:]
        elif line.startswith("branch "):
            cur["branch"] = line[7:].replace("refs/heads/", "", 1)
        elif line == "detached":
            cur["detached"] = True
        elif line.startswith("locked"):
            cur["locked"] = True
        elif line.startswith("prunable"):
            cur["prunable"] = True
        elif line == "bare":
            cur["bare"] = True
    return wts


def load_prs(main, prs_file, warnings):
    if prs_file:
        with open(prs_file) as f:
            return json.load(f)
    r = run(["gh", "pr", "list", "--state", "all", "--limit", "1000", "--json", PR_FIELDS], cwd=main)
    if r.returncode != 0:
        warnings.append("gh pr list failed (%s); merges proved only by containment in the default branch"
                        % (r.stderr.strip().splitlines() or ["no output"])[-1])
        return None
    return json.loads(r.stdout or "[]")


def load_open_issues(main, prs_file):
    if prs_file:
        path = os.path.join(os.path.dirname(prs_file), "issues.json")
        if os.path.exists(path):
            with open(path) as f:
                return {i["number"]: i.get("title", "") for i in json.load(f)}
        return {}
    r = run(["gh", "issue", "list", "--state", "open", "--limit", "1000", "--json", "number,title"], cwd=main)
    if r.returncode != 0:
        return {}
    return {i["number"]: i["title"] for i in json.loads(r.stdout or "[]")}


def has_commit(repo, sha):
    return git(repo, "cat-file", "-e", sha + "^{commit}").returncode == 0


def is_ancestor(repo, a, b):
    return git(repo, "merge-base", "--is-ancestor", a, b).returncode == 0


def count_between(repo, base, tip):
    out = git_out(repo, "rev-list", "--count", "%s..%s" % (base, tip))
    return int(out) if out and out.isdigit() else None


def scan_repo(path, args):
    warnings = []
    top = git_out(path, "rev-parse", "--show-toplevel")
    if not top:
        return {"error": "%s is not inside a git repository" % path}
    wts = parse_worktrees(top)
    main = wts[0]["path"] if wts and not wts[0]["bare"] else top
    origin = git_out(main, "remote", "get-url", "origin")

    if origin and not args.no_fetch:
        r = git(main, "fetch", "--prune", "--quiet", "origin", timeout=180)
        if r.returncode != 0:
            warnings.append("git fetch failed, remote state may be stale: " + r.stderr.strip()[-200:])

    default = None
    head_ref = git_out(main, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head_ref and "/" in head_ref:
        default = head_ref.split("/", 1)[1]
    for cand in ("main", "master"):
        if default is None and (git(main, "rev-parse", "--verify", "-q", "refs/remotes/origin/" + cand).returncode == 0
                                or git(main, "rev-parse", "--verify", "-q", "refs/heads/" + cand).returncode == 0):
            default = cand
    default = default or "main"
    base = ("origin/" + default) if git(main, "rev-parse", "--verify", "-q", "refs/remotes/origin/" + default).returncode == 0 else default

    prs = load_prs(main, args.prs_file, warnings) if origin or args.prs_file else None
    by_head = {}
    for pr in prs or []:
        if pr.get("isCrossRepository"):
            continue
        by_head.setdefault(pr["headRefName"], []).append(pr)
    open_issues = load_open_issues(main, args.prs_file) if prs is not None else {}

    locals_ = {}
    for line in (git_out(main, "for-each-ref", "--format=%(refname:short)%00%(objectname)%00%(upstream:short)%00%(committerdate:short)", "refs/heads") or "").splitlines():
        name, sha, upstream, date = line.split("\0")
        locals_[name] = {"sha": sha, "upstream": upstream, "date": date}
    remotes = {}
    if origin:
        for line in (git_out(main, "for-each-ref", "--format=%(refname:lstrip=3)%00%(objectname)", "refs/remotes/origin") or "").splitlines():
            name, sha = line.split("\0")
            if name != "HEAD":
                remotes[name] = sha
    stashes = {}
    for line in (git_out(main, "stash", "list", "--format=%gs") or "").splitlines():
        m = re.match(r"(?:WIP on|On) (.+?):", line)
        if m:
            stashes[m.group(1)] = stashes.get(m.group(1), 0) + 1

    disposable = load_disposable(main) + list(args.disposable or [])
    wt_by_branch = {w["branch"]: w for w in wts[1:] if w["branch"]}
    cwd = os.path.realpath(args.cwd or os.getcwd())
    launch_path = os.path.join(main, ".claude", "launch.json")
    launch = None
    if os.path.exists(launch_path):
        try:
            with open(launch_path) as f:
                launch = json.load(f)
        except (OSError, ValueError):
            warnings.append(".claude/launch.json could not be parsed; its entries were not checked")

    def launch_entries(wt_path):
        if not launch:
            return []
        rel = os.path.relpath(wt_path, main)
        hits = []
        for cfg in launch.get("configurations", []):
            blob = json.dumps(cfg)
            if wt_path in blob or (not rel.startswith("..") and rel in blob):
                hits.append(cfg.get("name", "?"))
        return hits

    def pr_issue_numbers(name, pr_list):
        nums = {int(n) for n in ISSUE_IN_NAME.findall(name)}
        for pr in pr_list:
            for ref in pr.get("closingIssuesReferences") or []:
                if isinstance(ref, dict) and "number" in ref:
                    nums.add(ref["number"])
        return sorted(nums)

    def merged_proof(sha, pr_list):
        """Return (proof text or None, merged PR, reason when not proved)."""
        merged = [p for p in pr_list if p["state"] == "MERGED"]
        for pr in merged:
            head = pr["headRefOid"]
            if sha == head:
                return "merged PR #%d (tip = PR head)" % pr["number"], pr, None
        for pr in merged:
            head = pr["headRefOid"]
            if not has_commit(main, head) and origin and not args.no_fetch:
                git(main, "fetch", "--quiet", "origin", "refs/pull/%d/head" % pr["number"])
            if has_commit(main, head) and is_ancestor(main, sha, head):
                return "merged PR #%d (tip behind PR head)" % pr["number"], pr, None
        if is_ancestor(main, sha, base):
            return "contained in %s" % base, (merged[0] if merged else None), None
        if merged:
            pr = merged[-1]
            if has_commit(main, pr["headRefOid"]):
                n = count_between(main, pr["headRefOid"], sha)
                return None, pr, "%s commit(s) after merged PR #%d's head" % (n, pr["number"])
            return None, pr, "merged PR #%d's head commit is not available locally" % pr["number"]
        return None, None, None

    items = []
    names = sorted(set(locals_) | set(remotes))
    for name in names:
        loc, rsha = locals_.get(name), remotes.get(name)
        wt = wt_by_branch.get(name)
        pr_list = by_head.get(name, [])
        item = {"key": name, "branch": name, "local_sha": loc["sha"] if loc else None,
                "remote_sha": rsha, "worktree": None, "pr": None,
                "issues": pr_issue_numbers(name, pr_list), "reasons": [], "notes": [],
                "actions": []}
        if wt:
            item["worktree"] = {"path": wt["path"], "head": wt["head"],
                                "app_worktree": "/.claude/worktrees/" in wt["path"],
                                "locked": wt["locked"], "launch_entries": launch_entries(wt["path"])}
        items.append(item)

        if name == default or PROTECTED.match(name):
            item["bucket"], item["reasons"] = "keep", ["protected branch"]
            continue
        open_pr = next((p for p in pr_list if p["state"] == "OPEN"), None)
        if open_pr:
            item["bucket"], item["reasons"] = "keep", ["open PR #%d" % open_pr["number"]]
            item["pr"] = {k: open_pr[k] for k in ("number", "state", "url", "title")}
            continue

        sha = loc["sha"] if loc else rsha
        proof, pr, why = merged_proof(sha, pr_list)
        if pr:
            item["pr"] = {k: pr[k] for k in ("number", "state", "url", "title", "headRefOid")}
        item["proof"] = proof

        if not loc:  # remote-only branch
            if proof:
                item["bucket"] = "safe"
                item["actions"] = ["delete_remote"]
            else:
                item["bucket"] = "keep"
                item["reasons"] = ["remote-only branch with work not in any merged PR"]
            continue

        needs = []
        if not proof:
            closed = next((p for p in pr_list if p["state"] == "CLOSED"), None)
            if why:
                needs.append(why)
            elif closed:
                n = count_between(main, base, sha)
                needs.append("PR #%d closed without merging; %s commit(s) not on %s" % (closed["number"], n, base))
                item["pr"] = {k: closed[k] for k in ("number", "state", "url", "title")}
            else:
                n = count_between(main, base, sha)
                pushed = "pushed" if rsha else "never pushed"
                needs.append("no PR; %s commit(s) not on %s; %s; last commit %s" % (n, base, pushed, loc["date"]))
        elif proof.startswith("contained") and not pr and wt:
            needs.append("no PR and the branch has a worktree: it may be work that has not started yet")

        if wt:
            if os.path.realpath(wt["path"]) == cwd or cwd.startswith(os.path.realpath(wt["path"]) + os.sep):
                item["bucket"], item["reasons"] = "keep", ["this session is working in this worktree"]
                continue
            state = worktree_state(wt["path"], main, disposable)
            item["worktree"]["state"] = state
            if wt["locked"]:
                needs.append("worktree is locked")
            needs.extend(worktree_blockers(state))
            item["actions"].append("prune_worktree" if state.get("missing") else "remove_worktree")
        elif name == _current_branch(main):
            needs.append("checked out in the main checkout (%s); switch that checkout to %s first" % (main, default))
        if stashes.get(name):
            needs.append("%d stash entr%s made on this branch" % (stashes[name], "y" if stashes[name] == 1 else "ies"))

        item["actions"].append("delete_local")
        if rsha:
            if rsha == sha or (proof and (rsha == (pr or {}).get("headRefOid")
                                          or is_ancestor(main, rsha, sha)
                                          or is_ancestor(main, rsha, base))):
                item["actions"].append("delete_remote")
            else:
                item["notes"].append("origin/%s has different commits; the remote branch is left alone" % name)
        if loc.get("upstream") and not rsha and item["remote_sha"] is None and origin:
            item["notes"].append("remote branch already deleted")

        item["bucket"] = "needs_look" if needs else "safe"
        item["reasons"] = needs

    # Worktrees with no branch: detached HEADs and prunable records.
    for wt in wts[1:]:
        if wt["branch"]:
            continue
        item = {"key": wt["path"], "branch": None, "local_sha": None, "remote_sha": None,
                "worktree": {"path": wt["path"], "head": wt["head"],
                             "app_worktree": "/.claude/worktrees/" in wt["path"],
                             "locked": wt["locked"], "launch_entries": launch_entries(wt["path"])},
                "pr": None, "issues": [], "reasons": [], "notes": [], "actions": []}
        items.append(item)
        state = worktree_state(wt["path"], main, disposable)
        item["worktree"]["state"] = state
        if state.get("missing") or wt["prunable"]:
            item["bucket"], item["proof"], item["actions"] = "safe", "worktree folder is gone", ["prune_worktree"]
            continue
        if os.path.realpath(wt["path"]) == cwd:
            item["bucket"], item["reasons"] = "keep", ["this session is working in this worktree"]
            continue
        needs = worktree_blockers(state)
        head = wt["head"]
        merged_heads = [p for prl in by_head.values() for p in prl if p["state"] == "MERGED"]
        proof = None
        if head and is_ancestor(main, head, base):
            proof = "detached HEAD contained in %s" % base
        else:
            for p in merged_heads:
                if head == p["headRefOid"]:
                    proof = "detached HEAD = merged PR #%d head" % p["number"]
                    break
        if not proof:
            needs.append("detached HEAD %s is not in %s or any merged PR" % ((head or "?")[:7], base))
        if wt["locked"]:
            needs.append("worktree is locked")
        item["proof"] = proof
        item["actions"] = ["remove_worktree"]
        item["bucket"] = "needs_look" if needs else "safe"
        item["reasons"] = needs

    if args.issue:
        items = [i for i in items if args.issue in i["issues"] or (i["pr"] and i["pr"]["number"] == args.issue)]

    main_branch = _current_branch(main)
    main_dirty = bool(git_out(main, "status", "--porcelain", "--untracked-files=no"))
    behind = count_between(main, "HEAD", base) if main_branch == default and base != default else 0
    still_open = {}
    for i in items:
        if i["bucket"] in ("safe", "needs_look"):
            for n in i["issues"]:
                if n in open_issues:
                    still_open.setdefault(n, {"title": open_issues[n], "branches": []})["branches"].append(i["key"])

    return {
        "repo": main, "name": os.path.basename(main), "origin": origin, "default": default,
        "base": base, "warnings": warnings, "items": items,
        "main_checkout": {"branch": main_branch, "dirty": main_dirty, "behind": behind,
                          "will_fast_forward": main_branch == default and not main_dirty and bool(behind)},
        "launch_json": launch_path if launch else None,
        "disposable": disposable,
        "open_issues_with_merged_work": {str(k): v for k, v in sorted(still_open.items())},
    }


def _current_branch(repo):
    return git_out(repo, "symbolic-ref", "--short", "-q", "HEAD")


def disp(path, main):
    """Shorter path for the report: relative to the repo's parent, else ~/..."""
    parent = os.path.dirname(main.rstrip("/"))
    if path.startswith(parent + "/"):
        return path[len(parent) + 1:]
    home = os.path.expanduser("~")
    return "~" + path[len(home):] if path.startswith(home + "/") else path


def short(sha):
    return sha[:7] if sha else "-"


def render(plan):
    out = []
    for r in plan["repos"]:
        if "error" in r:
            out.append("## %s\n\n%s\n" % (r.get("path", "?"), r["error"]))
            continue
        out.append("## %s (default branch `%s`)\n" % (r["name"], r["default"]))
        for w in r["warnings"]:
            out.append("> Warning: %s\n" % w)
        groups = {"safe": [], "needs_look": [], "keep": []}
        for i in r["items"]:
            groups[i["bucket"]].append(i)

        out.append("### Safe to remove (%d)\n" % len(groups["safe"]))
        if groups["safe"]:
            out.append("| Branch / worktree | Proof | Removes | Notes |\n|---|---|---|---|")
            for i in groups["safe"]:
                out.append("| %s | %s | %s | %s |" % (_label(i), i.get("proof") or "", _removes(i, r["repo"]), _notes(i)))
            out.append("")
        only_ignored = [i for i in groups["needs_look"]
                        if i["reasons"] and all(x.startswith(IGNORED_PREFIX) for x in i["reasons"])]
        other = [i for i in groups["needs_look"] if i not in only_ignored]
        out.append("### Needs a look (%d)\n" % len(groups["needs_look"]))
        if other:
            out.append("| Branch / worktree | Why it is held back | Worktree |\n|---|---|---|")
            for i in other:
                wt = disp(i["worktree"]["path"], r["repo"]) if i["worktree"] else "-"
                out.append("| %s | %s | %s |" % (_label(i), "; ".join(i["reasons"]), wt))
            out.append("")
        if only_ignored:
            out.append("Merged and clean, held back only by ignored files that removal would delete (%d):\n"
                       % len(only_ignored))
            out.append("| Branch / worktree | Ignored files |\n|---|---|")
            for i in only_ignored:
                out.append("| %s | %s |" % (_label(i), i["reasons"][0][len(IGNORED_PREFIX):]))
            out.append("")
        out.append("### Keep (%d)\n" % len(groups["keep"]))
        reasons = {}
        for i in groups["keep"]:
            reasons.setdefault("; ".join(i["reasons"]), []).append(i["key"])
        for why, keys in reasons.items():
            out.append("- %s: %s" % (why, preview(keys, 6)))
        out.append("")
        mc = r["main_checkout"]
        line = "Main checkout `%s` is on `%s`%s." % (disp(r["repo"], r["repo"]), mc["branch"] or "detached HEAD",
                                                   ", with uncommitted changes" if mc["dirty"] else "")
        if mc["will_fast_forward"]:
            line += " It is %d commit(s) behind `%s` and will be fast-forwarded." % (mc["behind"], r["base"])
        out.append(line + "\n")
        if r["open_issues_with_merged_work"]:
            out.append("### Issues still open whose work is merged (read-only)\n")
            for n, v in r["open_issues_with_merged_work"].items():
                out.append("- #%s %s (%s)" % (n, v["title"], ", ".join(v["branches"])))
            out.append("")
    return "\n".join(out)


def _label(i):
    s = "`%s`" % i["branch"] if i["branch"] else "detached worktree `%s`" % os.path.basename(i["key"])
    if i["pr"]:
        s += " (#%d)" % i["pr"]["number"]
    return s


def _removes(i, main):
    parts = []
    for a in i["actions"]:
        if a == "remove_worktree":
            parts.append("worktree %s%s" % (disp(i["worktree"]["path"], main), " (app-made)" if i["worktree"]["app_worktree"] else ""))
        elif a == "prune_worktree":
            parts.append("stale worktree record")
        elif a == "delete_local":
            parts.append("local %s" % short(i["local_sha"]))
        elif a == "delete_remote":
            parts.append("origin %s" % short(i["remote_sha"]))
    return "; ".join(parts)


def _notes(i):
    notes = list(i["notes"])
    if i["worktree"] and i["worktree"].get("launch_entries"):
        notes.append("launch.json: " + ", ".join(i["worktree"]["launch_entries"]))
    return "; ".join(notes)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", action="append", help="repository path (repeatable; default: current directory)")
    ap.add_argument("--issue", type=int, help="only items linked to this issue or PR number")
    ap.add_argument("--no-fetch", action="store_true", help="do not run git fetch --prune")
    ap.add_argument("--prs-file", help="PR JSON to use instead of calling gh (an issues.json beside it lists open issues)")
    ap.add_argument("--plan-out", help="where to write the JSON plan (default: a temp file)")
    ap.add_argument("--disposable", action="append",
                    help="ignored path to treat as throwaway for this run (glob; repeatable)")
    ap.add_argument("--cwd", help="the invoking session's working directory, kept out of the plan")
    args = ap.parse_args()

    repos = []
    for path in args.repo or [os.getcwd()]:
        res = scan_repo(os.path.abspath(os.path.expanduser(path)), args)
        res.setdefault("path", path)
        repos.append(res)
    plan = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "issue_filter": args.issue, "repos": repos}
    out = args.plan_out or os.path.join(tempfile.gettempdir(), "housekeeping-plan-%s.json"
                                        % datetime.now().strftime("%Y%m%d-%H%M%S"))
    with open(out, "w") as f:
        json.dump(plan, f, indent=2)
    print(render(plan))
    print("Plan written to %s" % out)


if __name__ == "__main__":
    main()
