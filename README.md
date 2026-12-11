# gitlog

TortoiseGit-style git dialogs for Linux, opened from Dolphin's right-click menu.

> **Scope:** this is not an attempt to recreate TortoiseGit. It reimplements a few of its most
> commonly used windows: commit, log, checkout/reset, merge/resolve and fetch/pull/push.

> **AI-generated:** this project was written entirely by an AI (Claude, via Claude Code),
> directed and tested by a human.

![Log window](docs/screenshots/log.png)

## Commit dialog

![Commit dialog](docs/screenshots/commit.png)

- Right-click any file or folder inside a git repo → **Git → Commit…**
  The dialog lists only changes under what you clicked; use the repo root to see everything.
- Every changed file is shown with **lines added / removed**, plus a selection total.
- Check the files to commit. Unversioned files are listed but unchecked by default.
- Write a message and commit (**Ctrl+Enter**). Optionally:
  - **New branch:** creates the branch from the current HEAD, switches to it, and commits there.
  - **Amend last commit** (with no files checked it changes only the message).
  - **Recent messages**; an unfinished message is kept as a draft if you cancel.
- Double-click a file to open its diff in your external diff tool (see [Diff tool](#diff-tool));
  right-click for the built-in diff and more actions.
- Right-click → **Discard changes…** puts the selected files back to the last commit (newly added
  files are kept and become unversioned). **Delete unversioned file…** permanently deletes them.
  Both ask first.
- Only the checked files are committed. Anything you already staged for other files stays staged.
  (During a merge, git requires the whole index to be committed.)

## Log window

- Right-click → **Git → Show log**. Opens on the history of what you clicked.
- **Whole project**: whole repo history instead of just the selected file(s)/folder(s).
- **All branches**: every local/remote branch and tag instead of only the current HEAD's ancestors.
- Commit graph with branch / tag / remote badges. The graph is hidden while a search filter is
  active (filtered commits don't form a connected graph).
- Select a commit to see its details, changed files with line deltas, and the diff
  ("All files", or click one file). Merges are diffed against their first parent.
  Double-click a file to open it in the external diff tool, or "All files" for a folder comparison.
  Click a parent SHA to jump to it. Right-click a commit to copy its SHA/message.
- **Search** (Ctrl+F) filters as you type: all fields (message, author, SHA prefix, refs),
  or one of Message / Author / SHA / Refs / Files.
- **Show** picks how many recent commits are loaded (default last 5,000). Search covers only what
  is loaded; when the limit is hit the status bar offers **load all history**.
- The status bar shows the current branch and how far it is ahead/behind its upstream.

### Checkout and reset

![Checkout dialog](docs/screenshots/checkout.png)

- **Checkout**: right-click a commit → *Checkout…*, or click a branch/tag badge to preselect that
  ref. Options: a local branch on the commit, a remote branch as a new tracking branch (name
  editable), a tag or the commit itself (detached HEAD), or a new branch at the commit. For local
  changes you can keep them (git refuses on conflict), stash them first, or discard them.
- **Reset**: right-click → *Reset current branch to here…* with Soft / Mixed / Hard. Shows how many
  commits leave the branch, and warns when the commit isn't in the branch's history.

## Merge and resolve conflicts

| Merge | Resolve |
|---|---|
| ![Merge dialog](docs/screenshots/merge.png) | ![Resolve window](docs/screenshots/resolve.png) |

- **Merge**: in the log window, right-click a commit → *Merge into main…* (or *Merge feature/x into
  main…* for one of its branches/tags). Choose the branch, tag or the commit itself, and:
  fast-forward when possible / always create a merge commit / fast-forward only; squash; don't
  commit (review first); stash local changes first; an optional message. Shows how many commits
  will be merged and whether a fast-forward is possible.
- If the merge conflicts, the **Resolve** window opens. It also opens after a pull that stops on
  conflicts, from Dolphin (**Git → Resolve conflicts…**), and from the log window's
  *Resolve conflicts* toolbar button, which appears while there are conflicts.
- **Resolve** lists the conflicted files and what happened to each (both modified, deleted by one
  side, both added). For the selected files:
  - **Resolve in KDiff3…** (or double-click): opens base, A and B in your merge tool; saving
    the result marks the file resolved. Uses git's `merge.guitool` / `merge.tool`, otherwise the
    first installed of Beyond Compare, Meld, KDiff3, P4Merge, Sublime Merge, Diffuse, TkDiff.
  - **Use A** / **Use B**: take one side's version (A = the branch you merge into, B = the one
    being merged); if that side deleted the file, it is deleted.
  - **Mark as resolved** after editing the file yourself (warns if conflict markers are left).
- **Commit** becomes available when nothing is left (with an editable message);
  **Abort merge** goes back to how things were before. The same window handles a rebase,
  cherry-pick or revert that stopped on conflicts (*Continue* instead of *Commit*), and conflicts
  left by a stash.

## Fetch, pull, push

| Pull | Push |
|---|---|
| ![Pull dialog](docs/screenshots/pull.png) | ![Push dialog](docs/screenshots/push.png) |

Dolphin → Git → Pull… / Push… / Fetch…, the toolbar buttons in the log window, or **Push…** in the
box shown after a commit. Each opens an options dialog, then a progress window with git's live
output. Cancel stops git.

- **Fetch**: one remote or all of them; prune deleted remote branches; fetch all tags.
- **Pull**: into the current branch from its upstream (or any remote branch); merge, rebase or
  fast-forward only (the default follows `pull.rebase` / `pull.ff`); local changes are stashed and
  re-applied. Shows how far you are ahead/behind as of the last fetch.
- **Push**: any local branch (or a detached HEAD) to any remote branch; sets the upstream by default
  when the branch has none; force-push refuses if the remote changed since your last fetch.
- When git stops on conflicts, rejects a push, or re-applying your local changes conflicts, the
  progress window says so in plain words.

Passwords and SSH passphrases are asked in a KDE prompt (`ksshaskpass`, which can remember them in
KWallet), never in a terminal.

## Diff tool

Double-clicking a file opens the diff in an external tool through `git difftool`. It uses git's
`diff.guitool` or `diff.tool` setting; if neither is set, the first installed of Beyond Compare,
Meld, KDiff3, Kompare, P4Merge, Sublime Merge, Diffuse or TkDiff. For example:

```bash
git config --global diff.guitool meld
```

Terminal tools such as vimdiff are skipped (there's no terminal to run them in). With no tool
available, the built-in diff is shown instead. For uncommitted changes the tool gets the real
working-tree file, so edits you save there go straight to your file.

## Install

Requires `git` and PyQt6 (`sudo apt install python3-pyqt6`).

```bash
bash install.sh         # installs ~/.local/bin/gitlog and the Dolphin service menu
bash install.sh --uninstall
```

The launcher points at this checkout, so code changes apply right away. Restart Dolphin if the
Git submenu doesn't show up.

Command line: `gitlog commit|log|resolve|fetch|pull|push [PATH ...]`.

## Big repositories

The windows stay responsive on large repos: git runs in the background, history streams in as it
loads, and closing a window stops its git processes. If it's still slow, the repo itself usually
needs maintenance. Many pack files and a stale commit-graph make every git command slow:

```bash
git count-objects -v                                 # "packs:" should be small
git commit-graph write --reachable --changed-paths  # fast history + per-path log
git maintenance run --task=incremental-repack       # or: git gc
```

## Development

See [DEVELOPMENT.md](DEVELOPMENT.md) for tests, test repositories, code layout and implementation notes.

## License

[MIT](LICENSE)
