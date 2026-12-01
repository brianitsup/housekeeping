#!/usr/bin/env bash
# Builds a throwaway repository for testing the housekeeping skill.
#   make-fixture.sh <dir>
# Creates <dir>/origin.git (stands in for GitHub), <dir>/repo (the clone),
# <dir>/repo-wt/* (worktrees), <dir>/prs.json and <dir>/issues.json (what
# `gh pr list` / `gh issue list` would return). PRs are "squash-merged": the
# merge lands on main as a new commit, so the branch tips are not ancestors of main.
set -euo pipefail
D="$(mkdir -p "$1" && cd "$1" && pwd)"
export GIT_AUTHOR_NAME=Fixture GIT_AUTHOR_EMAIL=fixture@example.test
export GIT_COMMITTER_NAME=Fixture GIT_COMMITTER_EMAIL=fixture@example.test
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
g() { git -c init.defaultBranch=main -c advice.detachedHead=false "$@"; }

g init -q --bare "$D/origin.git"
g clone -q "$D/origin.git" "$D/repo" 2>/dev/null
cd "$D/repo"
printf '/.claude/\n.env.local\nnode_modules/\nnotes/\n' > .gitignore
echo "# demo" > README.md
echo "SECRET=dev" > .env.local
g add -A && g commit -qm "initial" && g push -q origin main
g checkout -qb release/1.0 && g push -q origin release/1.0 && g checkout -q main

feature() { # name file pushed(1/0)
  g checkout -qb "$1" main
  echo "$1" > "$2" && g add -A && g commit -qm "$1: work"
  echo "$1 more" >> "$2" && g add -A && g commit -qm "$1: more"
  [ "$3" = 1 ] && g push -q -u origin "$1"
  g checkout -q main
}
feature issue-11-docs docs.md 1
feature issue-12-login login.txt 1
feature issue-14-search search.txt 1
feature issue-15-export export.txt 1
feature issue-16-reports reports.txt 1
feature issue-17-ui ui.txt 1
feature issue-18-draft draft.txt 1
feature issue-19-wip wip.txt 1
feature issue-20-stash stash.txt 1
feature scratch-idea idea.txt 0

sha() { g rev-parse "$1"; }
# bash 3.2 (macOS) has no associative arrays: keep the PR heads in a file.
for b in issue-11-docs issue-12-login issue-14-search issue-15-export issue-16-reports \
         issue-17-ui issue-18-draft issue-19-wip issue-20-stash; do echo "$b $(sha "$b")"; done > "$D/.heads"
head_of() { awk -v b="$1" '$1==b {print $2}' "$D/.heads"; }

# Squash-merge 11,12,14,15,16,17,20 on origin through a second clone, so the
# working clone's main is behind origin/main afterwards.
g clone -q "$D/origin.git" "$D/upstream" 2>/dev/null
cd "$D/upstream"
for b in issue-11-docs issue-12-login issue-14-search issue-15-export issue-16-reports issue-17-ui issue-20-stash; do
  g fetch -q origin "$b"
  g merge -q --squash FETCH_HEAD >/dev/null 2>&1 && g commit -qm "$b (squash)"
done
g push -q origin main
cd "$D" && rm -rf "$D/upstream"
cd "$D/repo"
g fetch -q origin

# Remote-only leftover: issue-11-docs exists on origin but not locally.
g branch -q -D issue-11-docs

# Worktrees in different states.
mkdir -p "$D/repo-wt"
for b in issue-12-login issue-14-search issue-16-reports issue-17-ui issue-19-wip; do
  g worktree add -q "$D/repo-wt/$b" "$b"
done
cp .env.local "$D/repo-wt/issue-14-search/.env.local"            # identical copy: disposable
mkdir -p "$D/repo-wt/issue-14-search/node_modules/x" && echo x > "$D/repo-wt/issue-14-search/node_modules/x/i.js"
echo "uncommitted" >> "$D/repo-wt/issue-16-reports/reports.txt"   # dirty
mkdir -p "$D/repo-wt/issue-17-ui/notes" && echo "only copy of my test notes" > "$D/repo-wt/issue-17-ui/notes/qa.md"
# issue-15-export: one local commit after the PR was merged
g checkout -q issue-15-export && echo late >> export.txt && g commit -qam "late fix after merge" && g checkout -q main
# issue-20-stash: a stash made on the branch
g checkout -q issue-20-stash && echo tmp >> stash.txt && g stash -q && g checkout -q main

mkdir -p .claude
cat > .claude/launch.json <<EOF
{
  "version": "0.0.1",
  "configurations": [
    {"name": "web", "runtimeExecutable": "npm", "runtimeArgs": ["run", "dev"], "port": 3000},
    {"name": "web-issue-12", "runtimeExecutable": "npm", "runtimeArgs": ["--prefix", "$D/repo-wt/issue-12-login", "run", "dev"], "port": 3012}
  ]
}
EOF

pr() { printf '{"number":%s,"state":"%s","headRefName":"%s","headRefOid":"%s","title":"%s","url":"https://example.test/pull/%s","isCrossRepository":false,"closingIssuesReferences":[]}' "$1" "$2" "$3" "$4" "$5" "$1"; }
{
  echo "["
  pr 30 MERGED issue-11-docs   "$(head_of issue-11-docs)"   "Docs";            echo ","
  pr 31 MERGED issue-12-login  "$(head_of issue-12-login)"  "Login";           echo ","
  pr 32 MERGED issue-14-search "$(head_of issue-14-search)" "Search";          echo ","
  pr 33 MERGED issue-15-export "$(head_of issue-15-export)" "Export";          echo ","
  pr 34 MERGED issue-16-reports "$(head_of issue-16-reports)" "Reports";       echo ","
  pr 35 MERGED issue-17-ui     "$(head_of issue-17-ui)"     "UI polish";       echo ","
  pr 36 CLOSED issue-18-draft  "$(head_of issue-18-draft)"  "Draft approach";  echo ","
  pr 37 OPEN   issue-19-wip    "$(head_of issue-19-wip)"    "Work in progress"; echo ","
  pr 38 MERGED issue-20-stash  "$(head_of issue-20-stash)"  "Stash case"
  echo "]"
} > "$D/prs.json"
echo '[{"number":16,"title":"Reports page"},{"number":17,"title":"UI polish"},{"number":19,"title":"WIP feature"}]' > "$D/issues.json"
rm -f "$D/.heads"
echo "fixture ready: $D/repo"
