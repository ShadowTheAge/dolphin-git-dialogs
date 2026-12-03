"""Git history loading and commit-graph layout. No Qt in here."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from typing import Iterator

from .git import _ENV, Repo, run

FIELD = "\x1f"
RECORD = "\x1e"
LOG_FORMAT = FIELD.join(["%H", "%P", "%an", "%ae", "%at", "%D", "%s", "%b"]) + RECORD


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
        a = ["log", f"--format={fmt}", "--date-order", "--decorate=full", "--no-color",
             "--encoding=UTF-8", *extra]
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
    if len(f) < 8:
        return None
    return Commit(
        sha=f[0], parents=f[1].split() if f[1] else [], author=f[2], email=f[3],
        time=int(f[4] or 0), refs=parse_refs(f[5]), subject=f[6],
        body=FIELD.join(f[7:]).strip(),
    )


def stream_log(repo: Repo, query: LogQuery, procs: list | None = None,
               batch: int = 1000) -> Iterator[list[Commit]]:
    """Yield commits in batches as git produces them. Append the Popen to `procs` so callers can kill it."""
    if not repo.has_head():
        return
    proc = subprocess.Popen(["git", "-c", "core.quotepath=false", *query.args(LOG_FORMAT)],
                            cwd=repo.root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_ENV)
    if procs is not None:
        procs.append(proc)
    graph = GraphBuilder()
    buf = ""
    out: list[Commit] = []
    try:
        while chunk := proc.stdout.read1(1 << 16):
            buf += chunk.decode("utf-8", errors="replace")
            *records, buf = buf.split(RECORD)
            for rec in records:
                c = parse_record(rec)
                if c:
                    c.graph = graph.add(c.sha, c.parents)
                    out.append(c)
            if len(out) >= batch:
                yield out
                out = []
        c = parse_record(buf)
        if c:
            c.graph = graph.add(c.sha, c.parents)
            out.append(c)
        if out:
            yield out
    finally:
        proc.stdout.close()
        proc.wait()


def stream_files(repo: Repo, query: LogQuery, procs: list | None = None) -> Iterator[tuple[str, str]]:
    """Yield (sha, newline-joined changed paths) for the same commits as `query`."""
    if not repo.has_head():
        return
    proc = subprocess.Popen(["git", "-c", "core.quotepath=false", *query.args(RECORD + "%H", ["--name-only", "--diff-merges=first-parent"])],
                            cwd=repo.root, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_ENV)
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


class GraphBuilder:
    """Assigns each commit a lane and records the line segments to draw.

    Rows must be fed in an order where children come before parents (git log does that).
    """

    def __init__(self):
        self.lanes: list[str | None] = []   # sha each lane is waiting for

    def _free(self) -> int:
        try:
            return self.lanes.index(None)
        except ValueError:
            self.lanes.append(None)
            return len(self.lanes) - 1

    def add(self, sha: str, parents: list[str]) -> GraphRow:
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


def commit_files(repo: Repo, sha: str) -> list[CommitFile]:
    """Files changed by a commit (merges: against the first parent)."""
    common = ["show", "--format=", "-M", "--diff-merges=first-parent", "-z", sha]
    names = run(common + ["--name-status"], repo.root).stdout.decode(errors="replace").split("\0")
    nums = run(common + ["--numstat"], repo.root).stdout.decode(errors="replace").split("\0")

    files: list[CommitFile] = []
    i = 0
    while i < len(names):
        st = names[i]
        i += 1
        if not st:
            continue
        if st[0] in "RC":
            files.append(CommitFile(names[i + 1], st[0], names[i], None, None))
            i += 2
        else:
            files.append(CommitFile(names[i], st[0], None, None, None))
            i += 1

    stats = {}
    i = 0
    while i < len(nums):
        rec = nums[i]
        i += 1
        if not rec:
            continue
        a, d, path = rec.split("\t", 2)
        if path == "":
            path = nums[i + 1]
            i += 2
        stats[path] = (None if a == "-" else int(a), None if d == "-" else int(d))
    for f in files:
        f.added, f.removed = stats.get(f.path, (None, None))
    return files


def commit_diff(repo: Repo, sha: str, paths: list[str] | None = None, max_bytes: int = 4_000_000) -> str:
    proc = run(["show", "--format=", "-M", "--diff-merges=first-parent", "--no-color", sha,
                "--", *(paths or [])], repo.root)
    data = proc.stdout
    if len(data) > max_bytes:
        return data[:max_bytes].decode(errors="replace") + "\n\n… diff truncated (too large to show) …\n"
    return data.decode(errors="replace")


def commit_details(repo: Repo, sha: str) -> dict:
    fmt = FIELD.join(["%H", "%P", "%an", "%ae", "%aI", "%cn", "%ce", "%cI", "%B"])
    f = run(["show", "-s", f"--format={fmt}", sha], repo.root).stdout.decode(errors="replace").split(FIELD)
    keys = ["sha", "parents", "author", "email", "date", "committer", "cemail", "cdate", "message"]
    d = dict(zip(keys, f))
    d["parents"] = d.get("parents", "").split()
    d["message"] = d.get("message", "").strip()
    return d
