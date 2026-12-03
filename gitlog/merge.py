"""Merging and conflict resolution (no Qt).

Conflicts are read from the index (`git ls-files -u`), which needs no working-tree scan, so this
stays fast on huge repositories. The same code handles conflicts left by a merge, a pull, a rebase,
a cherry-pick, a revert, or a stash that didn't apply cleanly.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .git import GitError, Repo, run

# which index stages exist -> what happened (1 = common ancestor, 2 = ours / A, 3 = theirs / B)
KINDS = {
    (1, 2, 3): "both modified",
    (2, 3): "both added",
    (1, 2): "deleted by B",
    (1, 3): "deleted by A",
    (2,): "added by A",
    (3,): "added by B",
    (1,): "both deleted",
}


@dataclass
class Conflict:
    path: str
    stages: tuple[int, ...]
    modes: dict[int, str]

    @property
    def kind(self) -> str:
        return KINDS.get(self.stages, "conflict")

    @property
    def can_use_tool(self) -> bool:
        """A merge tool needs both sides as regular files (no delete/modify, symlink, submodule)."""
        return 2 in self.stages and 3 in self.stages and all(
            m.startswith("100") for s, m in self.modes.items() if s in (2, 3))


def conflicts(repo: Repo) -> list[Conflict]:
    found: dict[str, Conflict] = {}
    for entry in repo.git("ls-files", "-u", "-z").split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, _sha, stage = meta.split()
        c = found.setdefault(path, Conflict(path, (), {}))
        c.stages = tuple(sorted({*c.stages, int(stage)}))
        c.modes[int(stage)] = mode
    return sorted(found.values(), key=lambda c: c.path)


@dataclass
class Operation:
    kind: str | None    # merge | rebase | cherry-pick | revert | None (e.g. a stash pop)
    ours: str           # label for side A (stage 2)
    theirs: str         # label for side B (stage 3)

    @property
    def title(self) -> str:
        return {"merge": "Merge", "rebase": "Rebase", "cherry-pick": "Cherry-pick",
                "revert": "Revert"}.get(self.kind or "", "Conflicts")


def _short(repo: Repo, rev: str) -> str:
    p = run(["log", "-1", "--format=%h %s", rev, "--"], repo.root, check=False)
    text = p.stdout.decode(errors="replace").strip()
    return text if len(text) <= 60 else text[:57] + "…"


def operation(repo: Repo) -> Operation:
    gd = repo.git_dir()
    branch = repo.git("branch", "--show-current").strip()
    head = branch or "HEAD (detached)"
    if (gd / "rebase-merge").is_dir() or (gd / "rebase-apply").is_dir():
        d = gd / "rebase-merge" if (gd / "rebase-merge").is_dir() else gd / "rebase-apply"
        onto = (d / "onto").read_text().strip() if (d / "onto").exists() else "HEAD"
        name = (d / "head-name").read_text().strip().removeprefix("refs/heads/") if (d / "head-name").exists() else ""
        theirs = _short(repo, "REBASE_HEAD") if (gd / "REBASE_HEAD").exists() else "your commit"
        return Operation("rebase", f"upstream ({onto[:8]})", f"{name}: {theirs}" if name else theirs)
    if (gd / "MERGE_HEAD").exists():
        theirs = None
        msg = gd / "MERGE_MSG"
        if msg.exists():
            m = re.match(r"Merge (?:branch|remote-tracking branch|tag|commit) '([^']+)'",
                         msg.read_text(errors="replace"))
            theirs = m.group(1) if m else None
        if theirs is None:
            theirs = (gd / "MERGE_HEAD").read_text().split()[0][:8]
        return Operation("merge", head, theirs)
    if (gd / "CHERRY_PICK_HEAD").exists():
        return Operation("cherry-pick", head, _short(repo, "CHERRY_PICK_HEAD"))
    if (gd / "REVERT_HEAD").exists():
        return Operation("revert", head, "revert of " + _short(repo, "REVERT_HEAD"))
    return Operation(None, f"{head} (ours)", "theirs / stashed changes")


# ---------------------------------------------------------------------- merge --
def merge_args(rev: str, ff: str = "ff", squash: bool = False, commit: bool = True,
               message: str | None = None, autostash: bool = False) -> list[str]:
    """ff: ff (fast-forward when possible) | no-ff | ff-only."""
    args = ["merge", "--no-edit"]
    if squash:
        args.append("--squash")
    else:
        args.append({"ff": "--ff", "no-ff": "--no-ff", "ff-only": "--ff-only"}[ff])
        if not commit:
            args.append("--no-commit")
    if autostash:
        args.append("--autostash")
    if message and not squash:
        args += ["-m", message]
    return args + [rev]


def merge(repo: Repo, args: list[str]) -> tuple[str, str]:
    """Run git merge. Returns (status, output), status "ok" or "conflicts"; raises GitError when
    git refused or failed without leaving conflicts (e.g. local changes in the way)."""
    p = run(args, repo.root, check=False)
    output = (p.stdout + p.stderr).decode(errors="replace").strip()
    if p.returncode == 0:
        return "ok", output
    if conflicts(repo):
        return "conflicts", output
    raise GitError(output or f"git merge failed with code {p.returncode}")


# -------------------------------------------------------------------- resolve --
def use_side(repo: Repo, paths: list[str], side: str) -> None:
    """Resolve to A ("ours") or B ("theirs"); if that side deleted the file, delete it."""
    stage = {"ours": 2, "theirs": 3}[side]
    by_path = {c.path: c for c in conflicts(repo)}
    keep = [p for p in paths if p in by_path and stage in by_path[p].stages]
    drop = [p for p in paths if p in by_path and stage not in by_path[p].stages]
    if keep:
        repo.git("checkout", f"--{side}", "--", *keep)
        repo.git("add", "--", *keep)
    if drop:
        repo.git("rm", "--quiet", "--force", "--ignore-unmatch", "--", *drop)


def has_markers(repo: Repo, path: str) -> bool:
    """Whether the working-tree file still contains conflict markers."""
    try:
        with open(Path(repo.root) / path, "rb") as f:
            return any(line.startswith((b"<<<<<<< ", b">>>>>>> ")) for line in f)
    except OSError:
        return False


def mark_resolved(repo: Repo, paths: list[str]) -> None:
    """Take the working-tree files as they are (a deleted file stays deleted)."""
    repo.git("add", "-A", "--", *paths)


def abort(repo: Repo, op: Operation) -> str:
    if op.kind is None:
        raise GitError("No merge, rebase, cherry-pick or revert is in progress.")
    return repo.git(op.kind, "--abort")


def finish(repo: Repo, op: Operation, message: str | None = None) -> str:
    """Commit the merge, or continue the rebase / cherry-pick / revert (which may stop again on
    the next conflict). No editor is opened: GIT_EDITOR=true keeps the prepared message."""
    if op.kind == "merge":
        if message and message.strip():
            p = run(["commit", "--cleanup=strip", "-F", "-"], repo.root, input=message.encode())
        else:
            p = run(["commit", "--no-edit"], repo.root)
    elif op.kind in ("rebase", "cherry-pick", "revert"):
        p = run([op.kind, "--continue"], repo.root, env={"GIT_EDITOR": "true"}, check=False)
        if p.returncode and not conflicts(repo):
            raise GitError((p.stdout + p.stderr).decode(errors="replace").strip())
    else:
        raise GitError("Nothing to commit: no merge is in progress.")
    return (p.stdout + p.stderr).decode(errors="replace").strip()


def mergetool_args(tool: str, path: str) -> list[str]:
    return ["-c", "mergetool.keepBackup=false", "mergetool", "--no-prompt", f"--tool={tool}", "--", path]


def launch_mergetool(repo: Repo, tool: str, path: str) -> subprocess.Popen:
    """`git mergetool` for one file: the tool gets base, A, B and the output file; git marks the
    file resolved when the tool reports success. Keeps the user's locale for the tool's UI."""
    env = {**os.environ, "GIT_LITERAL_PATHSPECS": "1"}
    return subprocess.Popen(["git", "-c", "core.quotepath=false", *mergetool_args(tool, path)],
                            cwd=Path(repo.root), env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
