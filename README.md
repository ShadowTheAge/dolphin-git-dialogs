# gitlog

TortoiseGit-style git dialogs for Linux, opened from Dolphin's right-click menu.

## Commit dialog

- Right-click any file or folder inside a git repo → **Git → Commit…**
  The dialog lists only changes under what you clicked; use the repo root to see everything.
- Every changed file is shown with **lines added / removed**, plus a selection total.
- Check the files to commit. Unversioned files are listed but unchecked by default.
- Write a message and commit (**Ctrl+Enter**). Optionally:
  - **New branch:** creates the branch from the current HEAD, switches to it, and commits there.
  - **Amend last commit** (with no files checked it changes only the message).
  - **Recent messages**; an unfinished message is kept as a draft if you cancel.
- Double-click a file to see its diff. Right-click for more actions.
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
  Click a parent SHA to jump to it. Right-click a commit to copy its SHA/message.
- **Search** (Ctrl+F) filters as you type: all fields (message, author, SHA prefix, refs),
  or one of Message / Author / SHA / Refs / Files.
- **Checkout**: right-click a commit → *Checkout…*, or click a branch/tag badge to preselect that
  ref. Options: a local branch on the commit, a remote branch as a new tracking branch (name
  editable), a tag or the commit itself (detached HEAD), or a new branch at the commit. For local
  changes you can keep them (git refuses on conflict), stash them first, or discard them.
- **Reset**: right-click → *Reset current branch to here…* with Soft / Mixed / Hard. Shows how many
  commits leave the branch, and warns when the commit isn't in the branch's history.
- **Show** picks how many recent commits are loaded (default last 5,000). Search covers only what
  is loaded; when the limit is hit the status bar offers **load all history**.

## Big repositories

All git work runs in background threads, and closing a window kills its git processes.
History streams in git's default (date) order. `--date-order`/`--topo-order` would make git
walk the whole history first. Diffs over 1 MB are cut off.

If it's still slow, the repo itself usually needs maintenance. Many pack files and a stale
commit-graph make every git command slow:

```bash
git count-objects -v                                 # "packs:" should be small
git commit-graph write --reachable --changed-paths  # fast history + per-path log
git maintenance run --task=incremental-repack       # or: git gc
```

## Install

Requires `git` and PyQt6 (`sudo apt install python3-pyqt6`).

```bash
bash install.sh         # installs ~/.local/bin/gitlog and the Dolphin service menu
bash install.sh --uninstall
```

The launcher points at this checkout, so code changes apply right away.
Command line: `gitlog commit [PATH ...]`, `gitlog log [PATH ...]`.

## Development

```bash
python3 -m unittest discover -s tests -t .
```

Layout: `gitlog/git.py` (git CLI wrapper, no Qt), `gitlog/history.py` (log loading + graph layout, no Qt),
`gitlog/commit_dialog.py`, `gitlog/log_window.py`, `gitlog/diff_view.py`.

When testing the UI headlessly, set `XDG_CONFIG_HOME` to a scratch folder so your real
settings (`~/.config/gitlog/gitlog.conf`) are left alone.
