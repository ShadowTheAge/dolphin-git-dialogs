# Development

## Running the tests

```bash
python3 -m unittest discover -s tests -t .
```

When testing the UI headlessly (`QT_QPA_PLATFORM=offscreen`), set `XDG_CONFIG_HOME` to a scratch
folder so your real settings (`~/.config/gitlog/gitlog.conf`) are left alone.

## Test repositories

```bash
python3 scripts/make_test_repos.py                # (re)creates testrepos/ (git-ignored)
python3 scripts/make_test_repos.py --big 200000   # also a big linear repo
```

All remotes are local bare repos, so nothing touches the network, and hashes are identical
on every run. `testrepos/work` has a diverged `main` (1 to push, 2 to pull), a branch to push,
a branch without upstream, a second remote with an extra branch and uncommitted changes;
`testrepos/conflict` conflicts on pull; `testrepos/merge` has branches that merge cleanly,
fast-forward, or conflict in every way (both modified, deleted by one side, both added);
also `noremote/` and `empty/`. See the script's
docstring for details. `tests/test_remote.py` builds the same repos in a temp folder.

The screenshots in `docs/screenshots/` are rendered from these repos.

## Layout

| File | Contents |
|---|---|
| `gitlog/git.py` | git CLI wrapper (status, commit, checkout, reset, remotes), no Qt |
| `gitlog/history.py` | log streaming, ref parsing, commit-graph lane layout, per-commit files/diff, no Qt |
| `gitlog/remote_ops.py` | fetch/pull/push argument builders, no Qt |
| `gitlog/jobs.py` | background threads with latest-wins channels |
| `gitlog/commit_dialog.py` | commit dialog |
| `gitlog/log_window.py` | log window, commit model, graph and ref-badge delegates |
| `gitlog/checkout_dialog.py` | checkout and reset dialogs |
| `gitlog/merge.py` | merge arguments, conflict list, resolve / abort / continue, no Qt |
| `gitlog/merge_dialog.py` | merge dialog and resolve window |
| `gitlog/remote_dialogs.py` | fetch/pull/push option dialogs and the progress window |
| `gitlog/diff_view.py` | diff highlighter and viewer, launching the external diff tool |
| `gitlog/difftool.py` | external diff tool detection and `git difftool` arguments, no Qt |
| `bin/gitlog`, `install.sh`, `servicemenu/` | launcher and Dolphin service menu |

## Implementation notes

- Everything goes through the `git` CLI with `GIT_LITERAL_PATHSPECS=1`, `GIT_OPTIONAL_LOCKS=0`,
  `LC_ALL=C`, `core.quotepath=false` and NUL-separated output (`--porcelain=v1 -z`, `--numstat -z`),
  so paths with spaces or unusual characters are handled.
- All git work runs in background threads; a newer request on the same channel makes older
  results be dropped. Every git process is tracked, and closing a window kills them.
- History streams in git's default (date) order in batches (200 first, then 1000).
  `--date-order`/`--topo-order` are avoided because they make git walk the whole history before
  printing anything (minutes on a large repo with a path filter). The graph builder tolerates
  parents that appear before their children.
- Path-limited history uses `--parents` so the graph shows rewritten (simplified) parents.
- Selecting a commit loads the file list first (`--raw`, trees only), then the diff (cut off at
  1 MB, git killed beyond that); line counts come from the diff, with `--numstat` as a fallback.
- Commits use `--pathspec-from-file` and `--only`, so only the checked files are committed and
  anything staged for other files stays staged (except during a merge).
- Network operations run in a `QProcess` with git's progress output shown live. Credentials go
  through `ksshaskpass` (`SSH_ASKPASS`/`GIT_ASKPASS`, `GIT_TERMINAL_PROMPT=0`); force-push uses
  `--force-with-lease`.
- External diffs run `git difftool --no-prompt --tool=X` detached from the window (the tool
  outlives it) and with the user's locale. git extracts the old versions to temp files and removes
  them when the tool exits. Several files use `--dir-diff`; untracked files use
  `--no-index /dev/null FILE` (exit code 1 there just means "different"). A failure within 1.5 s
  (unknown tool, tool not starting) falls back to the built-in viewer. Tests use a fake tool defined
  with `difftool.<name>.cmd`.
- Conflicts come from `git ls-files -u` (index only, no working-tree scan); the set of stages per
  path (1 base, 2 A/ours, 3 B/theirs) gives the conflict kind. The operation in progress is read
  from `.git` (`MERGE_HEAD`, `rebase-merge/`, `CHERRY_PICK_HEAD`, `REVERT_HEAD`).
- "Use A/B" is `checkout --ours/--theirs` + `add`, or `rm` when that side has no stage. Merge
  tools run through `git mergetool` (which marks the file resolved when the tool reports success);
  delete/modify conflicts, symlinks and submodules are not offered to the tool.
- Finishing a merge is `commit --cleanup=strip -F -`; a rebase / cherry-pick / revert is
  `--continue` with `GIT_EDITOR=true`, and may stop again on the next commit.
- With `--squash` / `--no-commit`, `--autostash` keeps the stash in `MERGE_AUTOSTASH` until the
  commit, which then re-applies it.
