"""Command lines for fetch / pull / push (pure functions, so they are easy to test)."""

from __future__ import annotations


def fetch_args(remote: str | None, prune: bool = True, tags: bool = False) -> list[str]:
    """remote=None fetches all remotes."""
    args = ["fetch", "--progress"]
    if prune:
        args.append("--prune")
    if tags:
        args.append("--tags")
    args += ["--all"] if remote is None else [remote]
    return args


def pull_args(remote: str, branch: str | None, mode: str = "merge", autostash: bool = True) -> list[str]:
    """mode: merge | rebase | ff-only."""
    args = ["pull", "--progress", {"merge": "--no-rebase", "rebase": "--rebase", "ff-only": "--ff-only"}[mode]]
    if autostash:
        args.append("--autostash")
    args.append(remote)
    if branch:
        args.append(branch)
    return args


def push_args(remote: str, local: str, remote_branch: str, set_upstream: bool = False,
              force: bool = False, tags: bool = False) -> list[str]:
    """local may be "HEAD" (detached); force uses --force-with-lease (refuses if the remote moved)."""
    args = ["push", "--progress"]
    if set_upstream and local != "HEAD":
        args.append("--set-upstream")
    if force:
        args.append("--force-with-lease")
    if tags:
        args.append("--tags")
    src = local if local == "HEAD" else f"refs/heads/{local}"
    args += [remote, f"{src}:refs/heads/{remote_branch}"]
    return args
