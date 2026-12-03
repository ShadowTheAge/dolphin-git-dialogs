#!/usr/bin/env python3
"""(Re)create the test repositories in ./testrepos (git-ignored).

    python3 scripts/make_test_repos.py            # recreate testrepos/
    python3 scripts/make_test_repos.py --big 200000   # also a big linear repo

Layout (all "remotes" are local bare repos, so nothing touches the network):

  upstream.git   bare "server" for origin
  backup.git     bare second remote, has a branch origin doesn't
  colleague/     another clone of upstream; already pushed 2 commits to main
  work/          the repo to play with:
                   main             diverged: 1 local commit to push, 2 upstream to pull
                   feature/login    tracks origin, 2 commits ahead (push)
                   feature/search   merged into main earlier (graph with merges)
                   local-only       no upstream (push with "set upstream")
                   tags v1.0 (pushed), v1.1 (local only)
                   uncommitted: 1 modified file, 1 staged file, 1 untracked file
                   remotes: origin, backup
  conflict/      main conflicts with upstream on the same line (pull -> conflict)
  merge/         branches to merge into main (no remote):
                   clean            merges without conflicts
                   ff-ahead         main can fast-forward to it
                   conflicts        both modified (2 files), deleted by B, both added
  noremote/      a few commits, no remotes
  empty/         git init, no commits
  big/           only with --big N: N linear commits (performance)

Dates and authors are fixed, so commit hashes are the same on every run.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "testrepos"
_clock = [1_700_000_000]


def env(author: str = "Alice") -> dict:
    _clock[0] += 3600
    date = f"{_clock[0]} +0100"
    email = f"{author.lower()}@example.com"
    return {
        **os.environ,
        "GIT_CONFIG_GLOBAL": "/dev/null",   # independent of the user's git config
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_NAME": author, "GIT_COMMITTER_EMAIL": email, "GIT_COMMITTER_DATE": date,
    }


def git(cwd: Path, *args: str, author: str = "Alice", input: str | None = None) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, env=env(author), input=input,
                       capture_output=True, text=True)
    if p.returncode:
        sys.exit(f"git {' '.join(args)} failed in {cwd}:\n{p.stderr}")
    return p.stdout


def write(repo: Path, rel: str, text: str) -> None:
    f = repo / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)


def commit(repo: Path, rel: str, text: str, msg: str, author: str = "Alice") -> None:
    write(repo, rel, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg, author=author)


def init(path: Path, bare: bool = False) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main", *(["--bare"] if bare else []))
    if not bare:
        git(path, "config", "commit.gpgsign", "false")
    return path


def clone(src: Path, dst: Path) -> Path:
    git(ROOT, "clone", "-q", str(src), str(dst))
    git(dst, "config", "commit.gpgsign", "false")
    return dst


def lines(*items: str) -> str:
    return "".join(f"{x}\n" for x in items)


def make() -> None:
    upstream = init(ROOT / "upstream.git", bare=True)
    backup = init(ROOT / "backup.git", bare=True)

    # --- shared history, pushed by the colleague -------------------------------
    col = clone(upstream, ROOT / "colleague")
    commit(col, "README.md", "# Demo app\n", "Initial commit", "Bob")
    commit(col, "src/app.py", lines("def main():", "    print('hello')"), "Add app entry point", "Bob")
    commit(col, "docs/guide.md", lines("# Guide", "Run app.py"), "Add user guide", "Bob")
    git(col, "switch", "-q", "-c", "feature/search")
    commit(col, "src/search.py", lines("def search(q):", "    return []"), "Add search stub", "Carol")
    commit(col, "src/search.py", lines("def search(q):", "    return [q]"), "Search returns the query", "Carol")
    git(col, "switch", "-q", "main")
    commit(col, "src/app.py", lines("def main():", "    print('hello, world')"), "Friendlier greeting", "Bob")
    git(col, "merge", "-q", "--no-ff", "-m", "Merge branch 'feature/search'", "feature/search", author="Bob")
    git(col, "tag", "-a", "v1.0", "-m", "Release 1.0", author="Bob")
    commit(col, "config/settings.ini", lines("[app]", "color = blue"), "Add settings file", "Bob")
    git(col, "push", "-q", "origin", "main", "feature/search", "v1.0")
    git(col, "switch", "-q", "-c", "feature/login")
    commit(col, "src/login.py", lines("def login(user):", "    return True"), "Add login stub", "Carol")
    git(col, "push", "-q", "-u", "origin", "feature/login")
    git(col, "switch", "-q", "main")

    # --- work: the main playground ----------------------------------------------
    work = clone(upstream, ROOT / "work")
    git(work, "switch", "-q", "--track", "origin/feature/login")
    commit(work, "src/login.py", lines("def login(user, password):", "    return bool(password)"),
           "Check the password")
    commit(work, "tests/test_login.py", lines("from src.login import login", "assert login('a', 'b')"),
           "Add login test")
    git(work, "switch", "-q", "main")
    commit(work, "docs/guide.md", lines("# Guide", "Run app.py", "", "## Login", "Use your account."),
           "Document login")
    git(work, "tag", "v1.1")
    git(work, "switch", "-q", "-c", "local-only")
    commit(work, "notes.txt", "scratch notes\n", "Local experiment")
    git(work, "switch", "-q", "main")
    git(work, "remote", "add", "backup", str(backup))
    git(work, "push", "-q", "backup", "main:main")

    # backup gets a branch origin doesn't have (fetch from all remotes)
    bk = clone(backup, ROOT / ".tmp-backup")
    git(bk, "switch", "-q", "-c", "hotfix/crash")
    commit(bk, "src/app.py", lines("def main():", "    print('hello')", "    return 0"), "Fix crash on exit", "Dave")
    git(bk, "push", "-q", "origin", "hotfix/crash")
    shutil.rmtree(bk)

    # colleague pushes 2 more commits to main -> work/main is now ahead 1, behind 2
    commit(col, "src/app.py", lines("def main():", "    print('hello, world')", "    return 0"),
           "Return exit code", "Bob")
    commit(col, "CHANGELOG.md", lines("# Changelog", "", "## 1.0", "- first release"), "Add changelog", "Bob")
    git(col, "push", "-q", "origin", "main")
    git(work, "fetch", "-q", "origin")   # work knows it's behind (pull can also fetch itself)

    # uncommitted changes in work
    write(work, "src/app.py", lines("def main():", "    print('hello, world!!')"))
    write(work, "src/new_module.py", "x = 1\n")
    git(work, "add", "src/new_module.py")
    write(work, "scratch.txt", "untracked\n")

    # --- conflict: local main and upstream change the same line -------------------
    con = clone(upstream, ROOT / "conflict")
    commit(con, "config/settings.ini", lines("[app]", "color = red"), "Make it red")

    # colleague then changes the same line and pushes
    commit(col, "config/settings.ini", lines("[app]", "color = green"), "Make it green", "Bob")
    git(col, "push", "-q", "origin", "main")
    git(con, "fetch", "-q")

    make_merge()

    # --- simple cases --------------------------------------------------------------
    nr = init(ROOT / "noremote")
    for i in range(1, 4):
        commit(nr, "file.txt", f"version {i}\n", f"Version {i}")
    init(ROOT / "empty")


def make_merge() -> None:
    m = init(ROOT / "merge")
    app = ["import sys", "", "def main():", "    print('hello')", "    return 0", "",
           "if __name__ == '__main__':", "    sys.exit(main())"]
    write(m, "app.py", lines(*app))
    write(m, "config.ini", lines("[app]", "color = blue", "size = 10"))
    write(m, "old.txt", lines("legacy notes"))
    git(m, "add", "-A")
    git(m, "commit", "-q", "-m", "Base")

    git(m, "switch", "-q", "-c", "clean")
    commit(m, "feature.py", lines("def feature():", "    return 42"), "Add feature module", "Carol")

    git(m, "switch", "-q", "-c", "conflicts", "main")
    commit(m, "config.ini", lines("[app]", "color = green", "size = 10"), "Make it green", "Bob")
    theirs = app.copy()
    theirs[3] = "    print('hello from the branch')"
    write(m, "app.py", lines(*theirs))
    write(m, "new.txt", lines("their version"))
    git(m, "rm", "-q", "old.txt")
    git(m, "add", "-A")
    git(m, "commit", "-q", "-m", "Rework greeting, drop old notes", author="Bob")

    git(m, "switch", "-q", "main")
    ours = app.copy()
    ours[3] = "    print('hello from main')"
    write(m, "app.py", lines(*ours))
    write(m, "config.ini", lines("[app]", "color = red", "size = 10"))
    write(m, "old.txt", lines("legacy notes", "still needed"))
    write(m, "new.txt", lines("our version"))
    git(m, "add", "-A")
    git(m, "commit", "-q", "-m", "Main: red, keep notes")

    git(m, "switch", "-q", "-c", "ff-ahead")
    commit(m, "docs.md", lines("# Docs"), "Add docs")
    git(m, "switch", "-q", "main")


def make_big(n: int) -> None:
    big = init(ROOT / "big")
    out = []
    for i in range(1, n + 1):
        msg = f"Commit {i}: change file{i % 500}"
        data = f"line {i}\n"
        out.append(f"commit refs/heads/main\nmark :{i}\n"
                   f"committer Bot <bot@example.com> {1_600_000_000 + i * 60} +0000\n"
                   f"data {len(msg.encode())}\n{msg}\n")
        if i > 1:
            out.append(f"from :{i - 1}\n")
        out.append(f"M 644 inline dir{i % 50}/file{i % 500}.txt\ndata {len(data)}\n{data}\n")
    subprocess.run(["git", "fast-import", "--quiet"], cwd=big, input="".join(out).encode(), check=True)
    git(big, "reset", "-q", "--hard")


def build(root: Path, big: int | None = None) -> None:
    """Create all test repos under `root` (also used by the unit tests)."""
    global ROOT
    ROOT = Path(root).resolve()
    if ROOT.exists():
        shutil.rmtree(ROOT)
    ROOT.mkdir(parents=True)
    _clock[0] = 1_700_000_000
    make()
    if big:
        make_big(big)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--big", type=int, metavar="N", help="also create big/ with N commits")
    args = ap.parse_args()
    build(ROOT, args.big)
    print(f"Test repositories created in {ROOT}")
    for p in sorted(ROOT.iterdir()):
        print("  ", p.name)


if __name__ == "__main__":
    main()
