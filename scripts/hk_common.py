"""Shared helpers for scan.py and apply.py. Standard library only."""

import fnmatch
import os
import subprocess

# Read-only git calls must not leave index locks behind (they block the next
# checkout/commit if the call is aborted), and nothing here may prompt.
ENV = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", LC_ALL="C")

# Ignored paths that are safe to lose: rebuilt by an install or a build.
CACHE_NAMES = {
    "node_modules", ".next", ".turbo", ".vercel", ".svelte-kit", ".nuxt", ".output",
    "dist", "build", "out", "coverage", ".cache", ".parcel-cache", ".vite",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv",
    ".tox", "target", ".gradle", "playwright-report", "test-results", "blob-report",
    ".DS_Store", ".eslintcache", ".wrangler", ".expo", "Pods", "DerivedData",
}
CACHE_SUFFIXES = (".tsbuildinfo", ".pyc", ".pyo", ".log")


def run(cmd, cwd=None, timeout=120):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                              env=ENV, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timed out after %ss" % timeout)
    except FileNotFoundError as e:
        return subprocess.CompletedProcess(cmd, 127, "", str(e))


def git(repo, *args, timeout=120):
    return run(["git", "-C", repo, *args], timeout=timeout)


def git_out(repo, *args):
    r = git(repo, *args)
    return r.stdout.strip() if r.returncode == 0 else None


def is_cache(rel):
    parts = [p for p in rel.rstrip("/").split("/") if p]
    if any(p in CACHE_NAMES or "cache" in p.lower() for p in parts):
        return True
    return rel.rstrip("/").endswith(CACHE_SUFFIXES)


def load_disposable(repo):
    """Ignored paths the user has declared throwaway for this repository.

    One glob per line in <git-common-dir>/info/housekeeping-disposable, e.g.
    `data/`. The file is local to the clone and never committed.
    """
    common = git_out(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not common:
        return []
    try:
        with open(os.path.join(common, "info", "housekeeping-disposable")) as f:
            return [l.strip() for l in f if l.strip() and not l.startswith("#")]
    except OSError:
        return []


def is_disposable(rel, patterns):
    bare = rel.rstrip("/")
    for pat in patterns:
        p = pat.rstrip("/").lstrip("/")
        if fnmatch.fnmatch(bare, p) or bare == p or bare.startswith(p + "/"):
            return True
    return False


def size_of(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" if unit == "B" else "%.0f %s") % (n, unit)
        n /= 1024.0


def same_file(a, b):
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            return fa.read() == fb.read()
    except OSError:
        return False


def worktree_state(path, main_path, disposable=()):
    """Describe what removing this worktree would lose.

    `git worktree remove` refuses modified and untracked files but deletes
    ignored files silently, so ignored files that are not caches ("keepers")
    are reported. A keeper that is a byte-identical copy of the same path in
    the main checkout (a copied .env.local, say) is not reported.
    """
    if not os.path.isdir(path):
        return {"missing": True}
    r = git(path, "status", "--porcelain=v1", "-z", "--untracked-files=normal",
            "--ignored=matching")
    if r.returncode != 0:
        return {"error": (r.stderr or "git status failed").strip()}
    modified, untracked, keepers = [], [], []
    fields = r.stdout.split("\0")
    i = 0
    while i < len(fields):
        entry = fields[i]
        i += 1
        if not entry:
            continue
        code, rel = entry[:2], entry[3:]
        if code[0] in "RC":
            i += 1  # rename/copy carries the original path as the next field
        if code == "!!":
            if is_cache(rel) or is_disposable(rel, disposable):
                continue
            src = os.path.join(path, rel)
            if os.path.isfile(src) and same_file(src, os.path.join(main_path, rel)):
                continue
            keepers.append("%s (%s)" % (rel, human(size_of(src))))
        elif code == "??":
            untracked.append(rel)
        else:
            modified.append(rel)
    return {
        "missing": False,
        "modified": modified,
        "untracked": untracked,
        "keepers": keepers,
        "submodules": os.path.exists(os.path.join(path, ".gitmodules")),
    }


def worktree_blockers(state):
    """Reasons a worktree cannot be removed cleanly; empty list means clean."""
    if state.get("missing"):
        return []
    if "error" in state:
        return ["git status failed: " + state["error"]]
    out = []
    if state["modified"]:
        out.append("%d modified file(s): %s" % (len(state["modified"]), preview(state["modified"])))
    if state["untracked"]:
        out.append("%d untracked file(s): %s" % (len(state["untracked"]), preview(state["untracked"])))
    if state["keepers"]:
        out.append(IGNORED_PREFIX + preview(state["keepers"]))
    if state["submodules"]:
        out.append("has submodules (git worktree remove would need --force)")
    return out


IGNORED_PREFIX = "ignored files removal would delete: "


def preview(items, n=4):
    shown = ", ".join(items[:n])
    return shown + (" (+%d more)" % (len(items) - n) if len(items) > n else "")
