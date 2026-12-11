"""Thin wrapper around the git command line. No Qt in here, so it is testable."""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

# git's well-known hash of the empty tree, used as "HEAD" in a repo with no commits yet.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

_ENV = {
    **os.environ,
    "GIT_LITERAL_PATHSPECS": "1",  # file names with * [ ] ? are taken literally
    "GIT_OPTIONAL_LOCKS": "0",     # status must not fight other git processes
    "LC_ALL": "C",
    "GIT_TERMINAL_PROMPT": "0",
}


class GitError(Exception):
    pass


# Every git process we start, so a closing window can kill them instead of waiting.
_live: set[subprocess.Popen] = set()
_live_lock = threading.Lock()


def popen(args: list[str], cwd: str | Path, *, env: dict | None = None, **kw) -> subprocess.Popen:
    """env: extra variables on top of the usual git environment."""
    proc = subprocess.Popen(["git", "-c", "core.quotepath=false", *args], cwd=cwd,
                            env={**_ENV, **env} if env else _ENV, **kw)
    with _live_lock:
        _live.add(proc)
    return proc


def forget(proc: subprocess.Popen) -> None:
    with _live_lock:
        _live.discard(proc)


def kill_all() -> None:
    with _live_lock:
        procs = list(_live)
    for p in procs:
        if p.poll() is None:
            p.kill()


def run(args: list[str], cwd: str | Path, *, input: bytes | None = None, env: dict | None = None,
        check: bool = True, ok_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
    p = popen(args, cwd, env=env, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        stdout, stderr = p.communicate(input)
    finally:
        forget(p)
    proc = subprocess.CompletedProcess(p.args, p.returncode, stdout, stderr)
    if p.returncode < 0:
        raise GitError("cancelled")
    if check and proc.returncode not in ok_codes:
        msg = proc.stderr.decode(errors="replace").strip() or proc.stdout.decode(errors="replace").strip()
        raise GitError(msg or f"git {' '.join(args)} failed with code {proc.returncode}")
    return proc


def out(args: list[str], cwd: str | Path, **kw) -> str:
    return run(args, cwd, **kw).stdout.decode(errors="replace")


@dataclass
class FileChange:
    path: str                 # path relative to repo root (new path for renames)
    xy: str                   # porcelain XY status code
    orig_path: str | None = None
    added: int | None = None  # None = binary / unknown
    removed: int | None = None

    @property
    def untracked(self) -> bool:
        return self.xy == "??"

    @property
    def conflicted(self) -> bool:
        return "U" in self.xy or self.xy in ("AA", "DD")

    @property
    def status(self) -> str:
        if self.untracked:
            return "Unversioned"
        if self.conflicted:
            return "Conflicted"
        x, y = self.xy[0], self.xy[1]
        for code, name in (("R", "Renamed"), ("C", "Copied"), ("A", "Added"),
                           ("D", "Deleted"), ("M", "Modified"), ("T", "Type changed")):
            if code in (x, y):
                return name
        return self.xy.strip() or "?"

    def commit_paths(self) -> list[str]:
        """Paths to hand to add/commit so the whole change (both sides of a rename) is included."""
        return [self.path, self.orig_path] if self.orig_path else [self.path]


class Repo:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    # ---- discovery ---------------------------------------------------------
    @classmethod
    def discover(cls, path: str | Path) -> "Repo":
        p = Path(path).resolve()
        start = p if p.is_dir() else p.parent
        while not start.exists():  # e.g. a file that was just deleted
            start = start.parent
        try:
            top = out(["rev-parse", "--show-toplevel"], start).strip()
        except GitError:
            raise GitError(f"Not inside a git repository:\n{p}") from None
        return cls(top)

    def relpath(self, path: str | Path) -> str:
        p = Path(path).resolve()
        try:
            rel = p.relative_to(self.root.resolve())
        except ValueError:
            raise GitError(f"{p} is not inside repository {self.root}") from None
        return rel.as_posix() or "."

    # ---- state -------------------------------------------------------------
    def git(self, *args: str, **kw) -> str:
        return out(list(args), self.root, **kw)

    def has_head(self) -> bool:
        return run(["rev-parse", "--verify", "-q", "HEAD"], self.root, check=False).returncode == 0

    def head_ref(self) -> str:
        return "HEAD" if self.has_head() else EMPTY_TREE

    def current_branch(self) -> str:
        name = self.git("branch", "--show-current").strip()
        if name:
            return name
        return "detached HEAD at " + self.git("rev-parse", "--short", "HEAD").strip()

    def git_dir(self) -> Path:
        return Path(self.git("rev-parse", "--absolute-git-dir").strip())

    def merge_in_progress(self) -> bool:
        return (self.git_dir() / "MERGE_HEAD").exists()

    def pending_message(self) -> str:
        """Message prepared by git for a merge / squash merge / revert / cherry-pick, if any."""
        gd = self.git_dir()
        f = gd / "MERGE_MSG" if (gd / "MERGE_MSG").exists() else gd / "SQUASH_MSG"
        if f.exists():
            lines = f.read_text(errors="replace").splitlines()
            return "\n".join(l for l in lines if not l.startswith("#")).strip()
        return ""

    def last_message(self) -> str:
        return self.git("log", "-1", "--format=%B").strip() if self.has_head() else ""

    # ---- changes -----------------------------------------------------------
    def changes(self, pathspecs: list[str] | None = None, untracked: bool = True) -> list[FileChange]:
        spec = ["--", *(pathspecs or [])]
        raw = self.git("status", "--porcelain=v1", "-z",
                       "--untracked-files=" + ("all" if untracked else "no"), *spec)
        items = raw.split("\0")
        result: list[FileChange] = []
        i = 0
        while i < len(items):
            entry = items[i]
            i += 1
            if len(entry) < 4:
                continue
            xy, path = entry[:2], entry[3:]
            orig = None
            if "R" in xy or "C" in xy:
                orig = items[i]
                i += 1
            result.append(FileChange(path, xy, orig))

        stats = self._numstat(pathspecs)
        for ch in result:
            if ch.untracked:
                ch.added, ch.removed = count_lines(self.root / ch.path), 0
                if ch.added is None:
                    ch.removed = None
            elif ch.path in stats:
                ch.added, ch.removed = stats[ch.path]
            elif ch.status == "Deleted":
                ch.added, ch.removed = 0, 0
        result.sort(key=lambda c: c.path.lower())
        return result

    def _numstat(self, pathspecs: list[str] | None) -> dict[str, tuple[int | None, int | None]]:
        """Line deltas of working tree vs HEAD (staged + unstaged), keyed by new path."""
        raw = self.git("diff", "--numstat", "-z", "-M", self.head_ref(), "--", *(pathspecs or []))
        parts = raw.split("\0")
        stats: dict[str, tuple[int | None, int | None]] = {}
        i = 0
        while i < len(parts):
            rec = parts[i]
            i += 1
            if not rec:
                continue
            a, d, path = rec.split("\t", 2)
            if path == "":  # rename: old and new path follow as separate fields
                path = parts[i + 1]
                i += 2
            stats[path] = (None if a == "-" else int(a), None if d == "-" else int(d))
        return stats

    def diff_text(self, change: FileChange) -> str:
        if change.untracked:
            proc = run(["diff", "--no-index", "--", "/dev/null", change.path], self.root, ok_codes=(0, 1))
            return proc.stdout.decode(errors="replace")
        paths = change.commit_paths()
        return self.git("diff", "-M", self.head_ref(), "--", *paths)

    # ---- actions -----------------------------------------------------------
    def valid_branch_name(self, name: str) -> bool:
        return bool(name) and run(["check-ref-format", "--branch", name], self.root, check=False).returncode == 0

    def branch_exists(self, name: str) -> bool:
        return run(["rev-parse", "--verify", "-q", f"refs/heads/{name}"], self.root, check=False).returncode == 0

    def commit(self, message: str, changes: list[FileChange], *, amend: bool = False,
               new_branch: str | None = None) -> str:
        """Commit exactly the given changes (other staged changes are left staged).

        Returns git's output.
        """
        if not message.strip():
            raise GitError("The commit message is empty.")
        if not changes and not amend:
            raise GitError("No files selected.")
        if new_branch:
            if not self.valid_branch_name(new_branch):
                raise GitError(f"'{new_branch}' is not a valid branch name.")
            if self.branch_exists(new_branch):
                raise GitError(f"Branch '{new_branch}' already exists.")

        paths: list[str] = []      # everything the commit should include
        add_paths: list[str] = []  # the subset that still exists in index or working tree
        for ch in changes:
            paths.extend(ch.commit_paths())
            if ch.xy[0] != "D":    # staged deletion: already gone from the index
                add_paths.append(ch.path)
        spec = ("\0".join(paths) + "\0").encode()
        add_spec = ("\0".join(add_paths) + "\0").encode()
        merging = self.merge_in_progress()

        log = []
        if new_branch:
            log.append(self._switch_new(new_branch))

        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write(message.rstrip() + "\n")
            msg_file = f.name
        try:
            args = ["commit", "-F", msg_file]
            if amend:
                args.append("--amend")
            if paths:
                if add_paths:
                    run(["add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"],
                        self.root, input=add_spec)
                if merging:
                    # git refuses partial commits during a merge: commit the whole index.
                    proc = run(args, self.root)
                else:
                    proc = run(args + ["--only", "--pathspec-from-file=-", "--pathspec-file-nul"],
                               self.root, input=spec)
            else:  # amend with no files: change only the message
                proc = run(args + ["--only"], self.root)
        finally:
            os.unlink(msg_file)
        log.append(proc.stdout.decode(errors="replace"))
        return "\n".join(s.strip() for s in log if s.strip())

    def _switch_new(self, name: str) -> str:
        proc = run(["switch", "-c", name], self.root)
        return (proc.stdout + proc.stderr).decode(errors="replace")

    # ---- discard / delete --------------------------------------------------
    def discard(self, changes: list[FileChange]) -> None:
        """Put tracked files back to their HEAD version, in the index and the working tree.

        A newly added file isn't in HEAD: it is only unstaged, and stays on disk as unversioned.
        """
        if any(c.untracked or c.conflicted for c in changes):
            raise GitError("Unversioned and conflicted files can't be discarded.")
        added: list[str] = []
        restore: list[str] = []
        for ch in changes:
            if "A" in ch.xy or "C" in ch.xy:
                added.append(ch.path)
            else:  # for a rename this brings the old name back and removes the new one
                restore.extend(ch.commit_paths())
        for args, paths in ((["rm", "--cached", "-f", "-q"], added),
                            (["restore", "--source=HEAD", "--staged", "--worktree"], restore)):
            if paths:
                run(args + ["--pathspec-from-file=-", "--pathspec-file-nul"], self.root,
                    input=("\0".join(paths) + "\0").encode())

    def delete_untracked(self, changes: list[FileChange]) -> None:
        """Permanently delete unversioned files."""
        if not changes:
            return
        paths = [c.path for c in changes]
        # the list may be stale: never delete something git tracks by now
        if self.git("ls-files", "-z", "--", *paths):
            raise GitError("Some of these files are no longer unversioned. Refresh and try again.")
        failed = []
        for path in paths:
            try:
                (self.root / path).unlink(missing_ok=True)
            except OSError as e:
                failed.append(f"{path}: {e.strerror}")
        if failed:
            raise GitError("Could not delete:\n" + "\n".join(failed))

    # ---- checkout / reset --------------------------------------------------
    def local_change_count(self) -> int:
        """Modified/staged tracked files (untracked files don't block a checkout)."""
        items = self.git("status", "--porcelain=v1", "-z", "--untracked-files=no").split("\0")
        n = i = 0
        while i < len(items):
            entry = items[i]
            i += 1
            if len(entry) > 3:
                n += 1
                if "R" in entry[:2] or "C" in entry[:2]:
                    i += 1  # the original path of a rename/copy follows
        return n

    def branch_sha(self, name: str) -> str | None:
        proc = run(["rev-parse", "--verify", "-q", f"refs/heads/{name}"], self.root, check=False)
        return proc.stdout.decode().strip() or None

    def count_commits(self, rev_range: str) -> int:
        return int(self.git("rev-list", "--count", rev_range).strip() or 0)

    def is_ancestor(self, a: str, b: str) -> bool:
        return run(["merge-base", "--is-ancestor", a, b], self.root, check=False).returncode == 0

    def checkout(self, target: "CheckoutTarget", local_changes: str = "keep") -> str:
        """local_changes: "keep" (carry them over; git refuses on conflict), "stash", "discard"."""
        if target.kind in ("remote", "new"):
            name = target.new_branch or ""
            if not self.valid_branch_name(name):
                raise GitError(f"'{name}' is not a valid branch name.")
            if self.branch_exists(name) and not target.force:
                raise GitError(f"Branch '{name}' already exists.")
        log = []
        if local_changes == "stash" and self.local_change_count():
            p = run(["stash", "push", "-m", f"gitlog: before checkout of {target.label}"], self.root)
            log.append(p.stdout.decode(errors="replace"))
        args = ["switch"]
        if local_changes == "discard":
            args.append("--discard-changes")
        if target.kind == "branch":
            args.append(target.ref)
        elif target.kind == "remote":
            args += ["-C" if target.force else "-c", target.new_branch, "--track", f"refs/remotes/{target.ref}"]
        elif target.kind == "new":
            args += ["-C" if target.force else "-c", target.new_branch, target.ref]
        elif target.kind == "tag":
            args += ["--detach", f"refs/tags/{target.ref}"]
        else:  # detached
            args += ["--detach", target.ref]
        p = run(args, self.root)
        log.append((p.stdout + p.stderr).decode(errors="replace"))
        return "\n".join(s.strip() for s in log if s.strip())

    # ---- remotes -----------------------------------------------------------
    def remotes(self) -> list[str]:
        return self.git("remote").split()

    def local_branches(self) -> list[str]:
        return self.git("for-each-ref", "--format=%(refname:short)", "refs/heads").split("\n")[:-1]

    def remote_branches(self, remote: str) -> list[str]:
        """Branch names (without the remote prefix) known for `remote`."""
        refs = self.git("for-each-ref", "--format=%(refname)", f"refs/remotes/{remote}/").split("\n")
        prefix = f"refs/remotes/{remote}/"
        return [r[len(prefix):] for r in refs if r.startswith(prefix) and r != prefix + "HEAD"]

    def upstream(self, branch: str) -> tuple[str, str] | None:
        """(remote, remote branch) the local branch tracks, or None."""
        remote = run(["config", f"branch.{branch}.remote"], self.root, check=False).stdout.decode().strip()
        merge = run(["config", f"branch.{branch}.merge"], self.root, check=False).stdout.decode().strip()
        if not remote or not merge or remote == ".":
            return None
        return remote, merge.removeprefix("refs/heads/")

    def ahead_behind(self, local: str, other: str) -> tuple[int, int] | None:
        p = run(["rev-list", "--left-right", "--count", f"{local}...{other}"], self.root, check=False)
        if p.returncode:
            return None
        a, b = p.stdout.decode().split()
        return int(a), int(b)

    def pull_default_mode(self) -> str:
        cfg = lambda k: run(["config", "--get", k], self.root, check=False).stdout.decode().strip().lower()
        if cfg("pull.rebase") in ("true", "merges", "interactive", "i", "m"):
            return "rebase"
        if cfg("pull.ff") == "only":
            return "ff-only"
        return "merge"

    def reset(self, sha: str, mode: str) -> str:
        if mode not in ("soft", "mixed", "hard"):
            raise GitError(f"unknown reset mode {mode}")
        p = run(["reset", f"--{mode}", sha], self.root)
        return (p.stdout + p.stderr).decode(errors="replace").strip()


@dataclass
class CheckoutTarget:
    kind: str                       # branch | remote | tag | detached | new
    ref: str                        # branch name, "origin/x", tag name, or commit sha
    new_branch: str | None = None   # for remote (local tracking branch) and new
    force: bool = False             # recreate new_branch if it already exists (switch -C)

    @property
    def label(self) -> str:
        return {"branch": f"branch {self.ref}", "remote": f"{self.ref} as {self.new_branch}",
                "tag": f"tag {self.ref}", "new": f"new branch {self.new_branch}"}.get(
            self.kind, f"commit {self.ref[:8]}")


def count_lines(path: Path) -> int | None:
    """Line count of a file, or None if it looks binary / is unreadable."""
    try:
        if path.is_dir() or path.is_symlink():
            return 1 if path.is_symlink() else None
        n = 0
        last = b""
        with open(path, "rb") as f:
            first = True
            while chunk := f.read(1 << 20):
                if first and b"\0" in chunk[:8000]:
                    return None
                first = False
                n += chunk.count(b"\n")
                last = chunk[-1:]
        if last and last != b"\n":
            n += 1
        return n
    except OSError:
        return None
