"""Open diffs in an external GUI diff tool through `git difftool` (no Qt).

git does the work: it extracts the old/new versions into temp files (or uses the working-tree
file directly), knows each tool's command line, and removes the temp files when the tool exits.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .git import EMPTY_TREE, Repo, run

# Built-in git difftool names with the program they need, in order of preference when nothing
# is configured.
GUI_TOOLS = [
    ("bc", "bcompare"),
    ("meld", "meld"),
    ("kdiff3", "kdiff3"),
    ("kompare", "kompare"),
    ("p4merge", "p4merge"),
    ("smerge", "smerge"),
    ("diffuse", "diffuse"),
    ("tkdiff", "tkdiff"),
]
_BINARIES = dict(GUI_TOOLS) | {"bc3": "bcompare", "bc4": "bcompare", "vscode": "code",
                               "gvimdiff": "gvim", "xxdiff": "xxdiff", "araxis": "compare"}
# Need a terminal, which a GUI app launched from Dolphin doesn't have.
TERMINAL_TOOLS = {"vimdiff", "vimdiff1", "vimdiff2", "vimdiff3",
                  "nvimdiff", "nvimdiff1", "nvimdiff2", "nvimdiff3", "emerge"}


def _config(repo: Repo, key: str) -> str | None:
    p = run(["config", "--get", key], repo.root, check=False)
    return p.stdout.decode().strip() or None if p.returncode == 0 else None


# Kompare only compares; the others can also merge.
MERGE_TOOLS = [(n, b) for n, b in GUI_TOOLS if n != "kompare"]


def find_tool(repo: Repo, merge: bool = False) -> str | None:
    """The diff tool (or merge tool) to use: the configured one (diff.guitool, then diff.tool;
    merge.guitool, then merge.tool) if it can run without a terminal, otherwise the first installed
    tool from GUI_TOOLS / MERGE_TOOLS. None if there's none."""
    keys = ("merge.guitool", "merge.tool") if merge else ("diff.guitool", "diff.tool")
    for key in keys:
        name = _config(repo, key)
        if not name or name in TERMINAL_TOOLS:
            continue
        binary = _BINARIES.get(name)
        if binary is None or shutil.which(binary):  # custom (difftool.<name>.cmd) tools are trusted
            return name
    for name, binary in (MERGE_TOOLS if merge else GUI_TOOLS):
        if shutil.which(binary):
            return name
    return None


def tool_label(name: str) -> str:
    return {"bc": "Beyond Compare", "bc3": "Beyond Compare", "bc4": "Beyond Compare",
            "meld": "Meld", "kdiff3": "KDiff3", "kompare": "Kompare", "p4merge": "P4Merge",
            "smerge": "Sublime Merge", "diffuse": "Diffuse", "tkdiff": "TkDiff",
            "vscode": "VS Code"}.get(name, name)


def worktree_args(repo: Repo, paths: list[str], untracked: bool = False, dir_diff: bool = False) -> list[str]:
    """HEAD (or nothing, in a repo without commits) vs. the working tree: what a commit would
    record for these files (a rename passes both its paths). dir_diff: one folder comparison
    for several files instead of one tool window after another."""
    if untracked:
        return ["--no-index", "--", os.devnull, *paths]
    return [*(["--dir-diff"] if dir_diff else []), "-M", repo.head_ref(), "--", *paths]


def commit_args(sha: str, parents: list[str], paths: list[str] | None, dir_diff: bool) -> list[str]:
    """A commit against its first parent (a root commit against the empty tree)."""
    base = parents[0] if parents else EMPTY_TREE
    return [*(["--dir-diff"] if dir_diff else []), "-M", base, sha, "--", *(paths or [])]


def exit_ok(args: list[str], code: int) -> bool:
    """git difftool exits 0, except with --no-index where 1 just means "the files differ"."""
    return code == 0 or (code == 1 and "--no-index" in args)


def launch(repo: Repo, tool: str, args: list[str]) -> subprocess.Popen:
    """Start `git difftool` without waiting for it. The tool outlives the window that opened it.
    Unlike other git calls this keeps the user's locale, so the tool's UI is in their language."""
    env = {**os.environ, "GIT_LITERAL_PATHSPECS": "1"}
    return subprocess.Popen(
        ["git", "-c", "core.quotepath=false", "difftool", "--no-prompt", f"--tool={tool}", *args],
        cwd=Path(repo.root), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE, start_new_session=True)
