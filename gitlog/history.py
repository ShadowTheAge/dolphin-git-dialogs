"""Git history loading and commit-graph layout. No Qt in here."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from typing import Iterator

from .git import GitError, Repo, forget, popen, run

FIELD = "\x1f"
RECORD = "\x1e"
LOG_FORMAT = FIELD.join(["%H", "%P", "%an", "%ae", "%at", "%cn", "%ce", "%ct", "%D", "%s", "%b"]) + RECORD


@dataclass(slots=True)
class Ref:
    kind: str   # "head" (local branch), "remote", "tag", "HEAD", "other"
    name: str   # short display name
    current: bool = False  # the branch HEAD points to


@dataclass(slots=True)
class GraphRow:
    col: int                                     # lane of this commit's node
    up: list[tuple[int, int]]                    # segments: top of row at lane a -> centre at lane b
    down: list[tuple[int, int]]                  # segments: centre at lane a -> bottom at lane b
    width: int                                   # lanes used in this row


@dataclass(slots=True)
class Commit:
    sha: str
    parents: list[str]
    author: str
    email: str
    time: int
    committer: str
    cemail: str
    ctime: int
    refs: list[Ref]
    subject: str
    body: str
    graph: GraphRow | None = None
    _haystack: str | None = field(default=None, repr=False)


@dataclass
class LogQuery:
    """What to load. `pathspecs` empty = whole project."""
    pathspecs: list[str]
    all_branches: bool
    limit: int | None            # None = everything

    def args(self, fmt: str, extra: list[str] = ()) -> list[str]:
        # No --date-order/--topo-order: on big repos they make git walk (and, with a path
        # filter, diff) the whole history before printing anything. Default order streams.
        a = ["log", f"--format={fmt}", "--decorate=full", "--no-color", "--encoding=UTF-8", *extra]
        if self.pathspecs:
            a.append("--parents")  # rewrite parents so the graph stays connected
        if self.limit:
            a.append(f"-n{self.limit}")
        a += ["--branches", "--remotes", "--tags", "HEAD"] if self.all_branches else ["HEAD"]
        return a + ["--", *self.pathspecs]


def parse_refs(decoration: str) -> list[Ref]:
    refs: list[Ref] = []
    head_target = None
    for part in filter(None, (p.strip() for p in decoration.split(","))):
        if part.startswith("HEAD -> "):
            head_target = part[8:]
            part = head_target
        elif part == "HEAD":
            refs.append(Ref("HEAD", "HEAD", True))
            continue
        if part.startswith("tag: "):
            part = part[5:]
        if part.startswith("refs/heads/"):
            refs.append(Ref("head", part[11:], part == head_target))
        elif part.startswith("refs/remotes/"):
            if not part.endswith("/HEAD"):
                refs.append(Ref("remote", part[13:]))
        elif part.startswith("refs/tags/"):
            refs.append(Ref("tag", part[10:]))
        else:
            refs.append(Ref("other", part.removeprefix("refs/")))
    order = {"HEAD": 0, "head": 1, "remote": 2, "tag": 3, "other": 4}
    refs.sort(key=lambda r: (not r.current, order[r.kind]))
    return refs


def parse_record(rec: str) -> Commit | None:
    rec = rec.lstrip("\n")
    if not rec:
        return None
    f = rec.split(FIELD)
    if len(f) < 11:
        return None
    return Commit(
        sha=f[0], parents=f[1].split() if f[1] else [], author=f[2], email=f[3],
        time=int(f[4] or 0), committer=f[5], cemail=f[6], ctime=int(f[7] or 0),
        refs=parse_refs(f[8]), subject=f[9], body=FIELD.join(f[10:]).strip(),
    )


def stream_log(repo: Repo, query: LogQuery, procs: list | None = None,
               batch: int = 1000, first_batch: int = 200) -> Iterator[list[Commit]]:
    """Yield commits in batches as git produces them. Append the Popen to `procs` so callers can kill it."""
    if not repo.has_head():
        return
    proc = popen(query.args(LOG_FORMAT), repo.root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if procs is not None:
        procs.append(proc)
    graph = GraphBuilder()
    buf = ""
    out: list[Commit] = []
    want = first_batch  # small first batch so the window fills quickly
    try:
        while chunk := proc.stdout.read1(1 << 16):
            buf += chunk.decode("utf-8", errors="replace")
            *records, buf = buf.split(RECORD)
            for rec in records:
                c = parse_record(rec)
                if c:
                    c.graph = graph.add(c.sha, c.parents)
                    out.append(c)
            if len(out) >= want:
                yield out
                out = []
                want = batch
        c = parse_record(buf)
        if c:
            c.graph = graph.add(c.sha, c.parents)
            out.append(c)
        if out:
            yield out
    finally:
        proc.stdout.close()
        proc.wait()
        forget(proc)


def stream_files(repo: Repo, query: LogQuery, procs: list | None = None) -> Iterator[tuple[str, str]]:
    """Yield (sha, newline-joined changed paths) for the same commits as `query`."""
    if not repo.has_head():
        return
    proc = popen(query.args(RECORD + "%H", ["--name-only", "--diff-merges=first-parent"]), repo.root,
                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if procs is not None:
        procs.append(proc)
    buf = ""

    def parse(rec: str):
        lines = rec.strip("\n").split("\n")
        return lines[0], "\n".join(l for l in lines[1:] if l)
    try:
        while chunk := proc.stdout.read1(1 << 16):
            buf += chunk.decode("utf-8", errors="replace")
            *records, buf = buf.split(RECORD)
            for rec in records:
                if rec.strip():
                    yield parse(rec)
        if buf.strip():
            yield parse(buf)
    finally:
        proc.stdout.close()
        proc.wait()
        forget(proc)


class GraphBuilder:
    """Assigns each commit a lane and records the line segments to draw.

    Rows should come children before parents. Git's default (date) order does that except
    with clock skew; a parent that was already shown simply gets no line.
    """

    def __init__(self):
        self.lanes: list[str | None] = []   # sha each lane is waiting for
        self.seen: set[str] = set()

    def _free(self) -> int:
        try:
            return self.lanes.index(None)
        except ValueError:
            self.lanes.append(None)
            return len(self.lanes) - 1

    def add(self, sha: str, parents: list[str]) -> GraphRow:
        self.seen.add(sha)
        parents = [p for p in parents if p not in self.seen]
        lanes = self.lanes
        hits = [i for i, s in enumerate(lanes) if s == sha]
        col = hits[0] if hits else self._free()

        up = []
        for i, s in enumerate(lanes):
            if s is None:
                continue
            up.append((i, col) if s == sha else (i, i))
        for i in hits:
            lanes[i] = None

        down = []
        new_lanes = {col}
        if parents:
            first = parents[0]
            if first in lanes:          # first parent already expected elsewhere: join that lane
                down.append((col, lanes.index(first)))
            else:
                lanes[col] = first
                down.append((col, col))
            for p in parents[1:]:
                if p in lanes:
                    j = lanes.index(p)
                else:
                    j = self._free()
                    lanes[j] = p
                    new_lanes.add(j)
                down.append((col, j))
        for i, s in enumerate(lanes):   # lanes passing straight through this row
            if s is not None and i not in new_lanes:
                down.append((i, i))

        while lanes and lanes[-1] is None:
            lanes.pop()
        width = max([col + 1] + [max(a, b) + 1 for a, b in up + down])
        return GraphRow(col, up, down, width)


@dataclass
class CommitFile:
    path: str
    status: str               # A M D R C T
    orig_path: str | None
    added: int | None
    removed: int | None


def commit_files(repo: Repo, sha: str, stats: bool = True) -> list[CommitFile]:
    """Files changed by a commit (merges: against the first parent).

    stats=False skips line counts: git then only compares trees and never reads file
    contents, which is much faster on big repos / slow disks.
    """
    opts = ["--raw", "--numstat"] if stats else ["--raw"]
    tok = run(["show", "--format=", "-M", "--diff-merges=first-parent", "-z", *opts, sha],
              repo.root).stdout.decode(errors="replace").split("\0")
    files: list[CommitFile] = []
    stats = {}
    i = 0
    while i < len(tok):
        t = tok[i]
        i += 1
        if not t:
            continue
        if t.startswith(":"):                      # raw: ":mode mode sha sha STATUS" then path(s)
            st = t.rsplit(" ", 1)[-1]
            if st[0] in "RC":
                files.append(CommitFile(tok[i + 1], st[0], tok[i], None, None))
                i += 2
            else:
                files.append(CommitFile(tok[i], st[0], None, None, None))
                i += 1
        else:                                      # numstat: "added\tremoved\tpath" or "a\td\t" old new
            a, d, path = t.split("\t", 2)
            if path == "":
                path = tok[i + 1]
                i += 2
            stats[path] = (None if a == "-" else int(a), None if d == "-" else int(d))
    for f in files:
        f.added, f.removed = stats.get(f.path, (None, None))
    return files


def commit_diff(repo: Repo, sha: str, paths: list[str] | None = None,
                max_bytes: int = 1_000_000) -> tuple[str, bool]:
    """(diff text, truncated). Cut off, and git stopped, after max_bytes so huge commits stay cheap."""
    proc = popen(["show", "--format=", "-M", "--diff-merges=first-parent", "--no-color", sha,
                  "--", *(paths or [])], repo.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    data = b""
    truncated = False
    try:
        while chunk := proc.stdout.read1(1 << 16):
            data += chunk
            if len(data) > max_bytes:
                truncated = True
                proc.kill()
                break
        err = proc.stderr.read()
    finally:
        proc.stdout.close()
        proc.stderr.close()
        proc.wait()
        forget(proc)
    if truncated:
        cut = data.rfind(b"\n", 0, max_bytes) + 1 or max_bytes
        return data[:cut].decode(errors="replace") + "\n… diff truncated (over 1 MB); select a single file …\n", True
    if proc.returncode:
        raise GitError(err.decode(errors="replace").strip() or "cancelled")
    return data.decode(errors="replace"), False


def diff_stats(diff: str) -> dict[str, tuple[int | None, int | None]]:
    """Per-file (added, removed) counted from a complete unified diff; None for binary files.

    Saves a separate `git show --numstat` run, which costs as much as the diff itself.
    Paths git had to quote (unusual characters) are skipped; callers fall back to numstat.
    """
    stats: dict[str, tuple[int | None, int | None]] = {}
    path = old = None
    add = rem = 0
    binary = in_hunks = False

    def flush():
        p = path or old
        if p is not None:
            stats[p] = (None, None) if binary else (add, rem)

    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            flush()
            path = old = None
            add = rem = 0
            binary = in_hunks = False
            rest = line[11:]
            # "a/X b/X": take the second half when both halves are the same length
            if rest.startswith("a/") and len(rest) % 2 == 1:
                half = (len(rest) - 1) // 2
                if rest[half] == " " and rest[2:half] == rest[half + 3:]:
                    path = rest[half + 3:]
        elif in_hunks:
            if line.startswith("+"):
                add += 1
            elif line.startswith("-"):
                rem += 1
        elif line.startswith("@@"):
            in_hunks = True
        elif line.startswith("+++ "):
            if line.startswith("+++ b/"):   # git appends a tab when the path has spaces
                path = line[6:].removesuffix("\t")
        elif line.startswith("--- a/"):
            old = line[6:].removesuffix("\t")
        elif line.startswith("rename to "):
            path = line[10:]
        elif line.startswith("Binary files "):
            binary = True
    flush()
    return stats
