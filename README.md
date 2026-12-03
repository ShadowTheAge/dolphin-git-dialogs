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

## Install

Requires `git` and PyQt6 (`sudo apt install python3-pyqt6`).

```bash
bash install.sh         # installs ~/.local/bin/gitlog and the Dolphin service menu
bash install.sh --uninstall
```

The launcher points at this checkout, so code changes apply right away.
Command line: `gitlog commit [PATH ...]`.

## Development

```bash
python3 -m unittest discover -s tests -t .
```

Layout: `gitlog/git.py` (git CLI wrapper, no Qt), `gitlog/commit_dialog.py`, `gitlog/diff_view.py`.
