"""Merge dialog (from the log window) and the conflict resolution window."""

from __future__ import annotations

import html
import subprocess

from PyQt6.QtCore import QEvent, Qt, QTimer
from PyQt6.QtGui import QColor, QGuiApplication
from PyQt6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QGroupBox, QHBoxLayout,
    QHeaderView, QLabel, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QRadioButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from .checkout_dialog import WARN, _commit_header, _GitDialog
from .difftool import find_tool, tool_label
from .git import GitError, Repo
from .history import Commit, Ref
from .jobs import Jobs
from .merge import (Conflict, Operation, abort, conflicts, finish, has_markers, launch_mergetool,
                    mark_resolved, merge, merge_args, operation, use_side)
from .style import ADDED, MUTED, REMOVED

OK = f"color: {ADDED};"


# ---------------------------------------------------------------------- merge --
class MergeDialog(_GitDialog):
    """Merge a commit (or one of its refs) into the current branch.

    After exec(): `self.status` is "ok" or "conflicts", `self.output` git's output,
    `self.uncommitted` is True when the result was left staged (squash / don't commit)."""

    ok_text = "Merge"

    def __init__(self, repo: Repo, commit: Commit, preselect: Ref | None = None, parent=None):
        super().__init__(repo, commit, parent)
        self.setWindowTitle("Merge")
        self.setMinimumWidth(540)
        self.ok_btn.setText(self.ok_text)
        self.status = ""
        self.uncommitted = False
        branch = repo.git("branch", "--show-current").strip()
        self.into = branch or "HEAD (detached)"

        what = QGroupBox("Merge")
        wl = QVBoxLayout(what)
        self.group = QButtonGroup(self)
        self.revs: list[tuple[QRadioButton, str, str]] = []   # radio, rev for git, label
        default = None
        for ref in commit.refs:
            if ref.kind not in ("head", "remote", "tag") or ref.current:
                continue
            kind = {"head": "Branch", "remote": "Remote branch", "tag": "Tag"}[ref.kind]
            rb = QRadioButton(f"{kind}  {ref.name}")
            self._add(wl, rb, ref.name, ref.name)
            if preselect is not None and (ref.kind, ref.name) == (preselect.kind, preselect.name):
                default = rb
            elif default is None and preselect is None:
                default = rb
        rb = QRadioButton(f"This commit  {commit.sha[:10]}")
        self._add(wl, rb, commit.sha, commit.sha[:10])
        (default or rb).setChecked(True)

        opts = QGroupBox("Options")
        ol = QVBoxLayout(opts)
        self.ff = {}
        for key, text in (("ff", "Fast-forward when possible, otherwise create a merge commit"),
                          ("no-ff", "Always create a merge commit (--no-ff)"),
                          ("ff-only", "Fast-forward only (fail if a merge commit would be needed)")):
            self.ff[key] = QRadioButton(text)
            ol.addWidget(self.ff[key])
        self.ff["ff"].setChecked(True)
        self.squash = QCheckBox("Squash: stage all changes as one new commit, without merging history")
        self.no_commit = QCheckBox("Don't commit: stop before committing so you can review the result")
        self.autostash = QCheckBox("Stash local changes first and re-apply them afterwards")
        self.autostash.setEnabled(False)
        for w in (self.squash, self.no_commit, self.autostash):
            ol.addWidget(w)
        self.squash.toggled.connect(self._options_changed)
        self.no_commit.toggled.connect(self._options_changed)

        self.message = QPlainTextEdit()
        self.message.setFixedHeight(60)
        self.message.setTabChangesFocus(True)
        msg_label = QLabel("Message (optional):")
        self.group.buttonToggled.connect(lambda *_: self._update_placeholder())
        self._update_placeholder()

        self.info = QLabel("Checking…")
        self.info.setWordWrap(True)

        lay = QVBoxLayout(self)
        into = QLabel(f"Into <b>{html.escape(self.into)}</b>:")
        lay.addWidget(into)
        lay.addWidget(_commit_header(commit))
        lay.addWidget(what)
        lay.addWidget(opts)
        lay.addWidget(msg_label)
        lay.addWidget(self.message)
        lay.addWidget(self.info)
        lay.addWidget(self.buttons)

        sha = commit.sha
        self.jobs.start("info", lambda: (repo.is_ancestor(sha, "HEAD"), repo.is_ancestor("HEAD", sha),
                                         repo.count_commits(f"HEAD..{sha}"), repo.local_change_count()),
                        self._info)

    def _add(self, layout, rb: QRadioButton, rev: str, label: str) -> None:
        self.group.addButton(rb)
        layout.addWidget(rb)
        self.revs.append((rb, rev, label))

    def rev(self) -> tuple[str, str]:
        return next((rev, label) for rb, rev, label in self.revs if rb.isChecked())

    def _update_placeholder(self) -> None:
        rev, label = self.rev()
        kind = "commit" if rev == self.commit.sha else "branch"
        self.message.setPlaceholderText(f"Default: Merge {kind} '{label}'")

    def _options_changed(self) -> None:
        squash = self.squash.isChecked()
        for rb in self.ff.values():
            rb.setEnabled(not squash)
        self.no_commit.setEnabled(not squash)
        self.message.setEnabled(not squash)

    def _info(self, r) -> None:
        if isinstance(r, Exception):
            self.info.setText(str(r))
            return
        merged, can_ff, n, local = r
        if local:
            self.autostash.setEnabled(True)
            self.autostash.setChecked(True)
            self.autostash.setText(f"Stash local changes ({local} file{'s' if local != 1 else ''}) first "
                                   "and re-apply them afterwards")
        if merged:
            self.info.setText(f"Already merged: the commit is part of {self.into}'s history.")
            self.info.setStyleSheet(WARN)
            self.ok_btn.setEnabled(False)
            return
        msg = f"{n} commit{'s' if n != 1 else ''} will be merged."
        if can_ff:
            msg += " A fast-forward is possible (no merge commit needed)."
        self.info.setText(msg)
        self.info.setStyleSheet("color: gray;")

    def args(self) -> list[str]:
        ff = next(k for k, rb in self.ff.items() if rb.isChecked())
        return merge_args(self.rev()[0], ff, squash=self.squash.isChecked(),
                          commit=not self.no_commit.isChecked(),
                          message=self.message.toPlainText().strip() or None,
                          autostash=self.autostash.isEnabled() and self.autostash.isChecked())

    def _go(self) -> None:
        args = self.args()
        self.uncommitted = self.squash.isChecked() or self.no_commit.isChecked()
        self._run(lambda: merge(self.repo, args), "Merging…")

    def _done(self, result) -> None:
        if not isinstance(result, Exception):
            self.status, result = result
        super()._done(result)


# -------------------------------------------------------------------- resolve --
class ResolveDialog(QDialog):
    """Conflicted files of the current merge / rebase / cherry-pick / revert / stash."""

    def __init__(self, repo: Repo, parent=None):
        super().__init__(parent)
        self.repo = repo
        self.jobs = Jobs(self)
        self.setWindowTitle("Resolve conflicts")
        self.resize(820, 560)
        self.seen: set[str] = set()       # paths conflicted at some point while the window is open
        self.current: dict[str, Conflict] = {}
        self.op = Operation(None, "A", "B")
        self.tool_proc: subprocess.Popen | None = None
        self.tool_path = ""
        self.output = ""
        self.finished_op = False

        self.header = QLabel()
        self.header.setWordWrap(True)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["File", "Conflict", "State"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        h = self.tree.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemDoubleClicked.connect(lambda it, _c: self.resolve_in_tool(it.data(0, Qt.ItemDataRole.UserRole)))
        self.tree.itemSelectionChanged.connect(self._update_buttons)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)

        self.tool = find_tool(repo, merge=True)
        self.tool_btn = QPushButton(f"Resolve in {tool_label(self.tool)}…" if self.tool else "Resolve in tool…")
        self.tool_btn.setToolTip("Double-click a file. Opens base, A and B in the merge tool; "
                                 "saving the result marks the file resolved.")
        self.ours_btn = QPushButton("Use A")
        self.theirs_btn = QPushButton("Use B")
        self.mark_btn = QPushButton("Mark as resolved")
        self.mark_btn.setToolTip("Take the file as it is now in the working tree (after editing it yourself)")
        self.open_btn = QPushButton("Open file")
        self.tool_btn.clicked.connect(lambda: self.resolve_in_tool(self._selected()[0] if self._selected() else None))
        self.ours_btn.clicked.connect(lambda: self.use("ours"))
        self.theirs_btn.clicked.connect(lambda: self.use("theirs"))
        self.mark_btn.clicked.connect(self.mark)
        self.open_btn.clicked.connect(self.open_files)
        actions = QHBoxLayout()
        for b in (self.tool_btn, self.ours_btn, self.theirs_btn, self.mark_btn, self.open_btn):
            actions.addWidget(b)
        actions.addStretch(1)

        self.msg_label = QLabel("Commit message:")
        self.message = QPlainTextEdit()
        self.message.setFixedHeight(90)
        self.status = QLabel()
        self.status.setWordWrap(True)

        self.abort_btn = QPushButton("Abort")
        self.abort_btn.clicked.connect(self.abort)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh)
        self.commit_btn = QPushButton("Commit")
        self.commit_btn.setDefault(True)
        self.commit_btn.clicked.connect(self.commit)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.addWidget(self.abort_btn)
        bottom.addStretch(1)
        bottom.addWidget(refresh)
        bottom.addWidget(self.commit_btn)
        bottom.addWidget(close)

        lay = QVBoxLayout(self)
        lay.addWidget(self.header)
        lay.addWidget(self.tree, 1)
        lay.addLayout(actions)
        lay.addWidget(self.msg_label)
        lay.addWidget(self.message)
        lay.addWidget(self.status)
        lay.addLayout(bottom)

        self.refresh(first=True)

    # ---- state -------------------------------------------------------------
    def refresh(self, first: bool = False) -> None:
        try:
            self.op = operation(self.repo)
            found = conflicts(self.repo)
        except GitError as e:
            self.status.setText(str(e))
            self.status.setStyleSheet(f"color: {REMOVED};")
            return
        self.current = {c.path: c for c in found}
        self.seen |= set(self.current)
        selected = set(self._selected())

        e = html.escape
        a, b = e(self.op.ours), e(self.op.theirs)
        if self.op.kind == "merge":
            head = f"Merging <b>{b}</b> into <b>{a}</b>."
        elif self.op.kind == "rebase":
            head = f"Rebasing: replaying <b>{b}</b> onto <b>{a}</b>."
        elif self.op.kind == "cherry-pick":
            head = f"Cherry-picking <b>{b}</b> onto <b>{a}</b>."
        elif self.op.kind == "revert":
            head = f"Reverting on <b>{a}</b>: {b}."
        else:
            head = "Conflicted files (no merge, rebase or cherry-pick in progress, e.g. after a stash pop)."
        self.header.setText(f"{head}<br><span style='color:gray'>A = {a}, &nbsp; B = {b}</span>")
        self.setWindowTitle(f"Resolve conflicts – {self.op.title}")
        self.ours_btn.setText(f"Use A ({self._short(self.op.ours)})")
        self.theirs_btn.setText(f"Use B ({self._short(self.op.theirs)})")
        self.ours_btn.setToolTip(f"Take {self.op.ours}'s version of the selected files")
        self.theirs_btn.setToolTip(f"Take {self.op.theirs}'s version of the selected files")

        self.tree.clear()
        for path in sorted(self.seen):
            c = self.current.get(path)
            it = QTreeWidgetItem([path, c.kind if c else "", "Conflicted" if c else "Resolved"])
            it.setData(0, Qt.ItemDataRole.UserRole, path)
            color = QColor(REMOVED if c else ADDED)
            for col in (0, 2):
                it.setForeground(col, color)
            it.setForeground(1, QColor(MUTED))
            self.tree.addTopLevelItem(it)
            it.setSelected(path in selected)
        if first and self.tree.topLevelItemCount():
            first_conflict = next((self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())
                                   if self.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole) in self.current),
                                  self.tree.topLevelItem(0))
            self.tree.setCurrentItem(first_conflict)

        has_msg = self.op.kind == "merge"
        self.msg_label.setVisible(has_msg)
        self.message.setVisible(has_msg)
        if has_msg and (first or not self.message.toPlainText().strip()):
            self.message.setPlainText(self.repo.pending_message())
        self.abort_btn.setVisible(self.op.kind is not None)
        self.abort_btn.setText(f"Abort {self.op.title.lower()}")
        self.commit_btn.setText({"merge": "Commit", "rebase": "Continue rebase",
                                 "cherry-pick": "Continue cherry-pick", "revert": "Continue revert"}
                                .get(self.op.kind or "", "Done"))
        left = len(self.current)
        if self.tool_proc is not None:
            self._set_status(f"Waiting for {tool_label(self.tool)} to close ({self.tool_path})…", "color: gray;")
        elif left:
            self._set_status(f"{left} conflicted file{'s' if left != 1 else ''} left.", f"color: {REMOVED};")
        elif self.op.kind:
            self._set_status(f"All conflicts are resolved: {self.commit_btn.text().lower()} to finish.", OK)
        else:
            self._set_status("All conflicts are resolved.", OK)
        self._update_buttons()

    @staticmethod
    def _short(label: str) -> str:
        return label if len(label) <= 24 else label[:23] + "…"

    def _set_status(self, text: str, style: str) -> None:
        self.status.setText(text)
        self.status.setStyleSheet(style)

    def _selected(self) -> list[str]:
        return [it.data(0, Qt.ItemDataRole.UserRole) for it in self.tree.selectedItems()]

    def _selected_conflicts(self) -> list[str]:
        return [p for p in self._selected() if p in self.current]

    def _update_buttons(self) -> None:
        sel = self._selected_conflicts()
        busy = self.tool_proc is not None
        one = len(sel) == 1 and self.current[sel[0]].can_use_tool
        self.tool_btn.setEnabled(bool(self.tool) and one and not busy)
        for b in (self.ours_btn, self.theirs_btn, self.mark_btn):
            b.setEnabled(bool(sel) and not busy)
        self.open_btn.setEnabled(bool(self._selected()))
        self.commit_btn.setEnabled(not self.current and not busy)

    def changeEvent(self, event) -> None:
        # coming back from an editor / file manager: pick up what changed there
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and self.tool_proc is None:
            QTimer.singleShot(0, self.refresh)
        super().changeEvent(event)

    # ---- actions -----------------------------------------------------------
    def resolve_in_tool(self, path: str | None) -> None:
        if not path or path not in self.current or self.tool_proc is not None:
            return
        c = self.current[path]
        if not c.can_use_tool:
            QMessageBox.information(self, "Resolve", f"{path}: {c.kind}.\n\nThere is nothing to merge line by "
                                    "line: choose A or B, or edit the file and mark it as resolved.")
            return
        if not self.tool:
            QMessageBox.information(self, "Resolve", "No merge tool found. Install Meld or KDiff3 (or set git's "
                                    "merge.guitool), or edit the file and mark it as resolved.")
            return
        try:
            self.tool_proc = launch_mergetool(self.repo, self.tool, path)
        except OSError as e:
            QMessageBox.critical(self, "Resolve", str(e))
            return
        self.tool_path = path
        self._poll = QTimer(self)
        self._poll.timeout.connect(self._check_tool)
        self._poll.start(300)
        self.refresh()

    def _check_tool(self) -> None:
        if self.tool_proc is None or self.tool_proc.poll() is None:
            return
        self._poll.stop()
        proc, path = self.tool_proc, self.tool_path
        self.tool_proc = None
        out = proc.stdout.read().decode(errors="replace").strip()
        self.refresh()
        if path in self.current:
            last = out.splitlines()[-1] if out else ""
            self._set_status(f"{path} is still conflicted (the tool was closed without saving a result). {last}",
                             WARN)

    def use(self, side: str) -> None:
        paths = self._selected_conflicts()
        if not paths:
            return
        self._git(lambda: use_side(self.repo, paths, side))

    def mark(self) -> None:
        paths = self._selected_conflicts()
        marked = [p for p in paths if has_markers(self.repo, p)]
        if marked and QMessageBox.warning(
                self, "Resolve", "These files still contain conflict markers (<<<<<<< / >>>>>>>):\n\n"
                + "\n".join(marked) + "\n\nMark them as resolved anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._git(lambda: mark_resolved(self.repo, paths))

    def open_files(self) -> None:
        for p in self._selected()[:10]:
            f = self.repo.root / p
            if f.exists():
                subprocess.Popen(["xdg-open", str(f)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _git(self, fn) -> None:
        try:
            fn()
        except GitError as e:
            QMessageBox.critical(self, "Resolve", str(e))
        self.refresh()

    def abort(self) -> None:
        what = self.op.title.lower()
        if QMessageBox.warning(
                self, "Abort", f"Abort the {what}? Everything goes back to how it was before the {what} "
                "started; conflict resolutions done so far are lost.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._run_final(lambda: abort(self.repo, self.op), f"Aborted the {what}.")

    def commit(self) -> None:
        if self.op.kind is None:
            self.accept()
            return
        op, msg = self.op, self.message.toPlainText() if self.op.kind == "merge" else None
        self._run_final(lambda: finish(self.repo, op, msg), None)

    def _run_final(self, fn, summary: str | None) -> None:
        for b in (self.commit_btn, self.abort_btn):
            b.setEnabled(False)
        self.setCursor(Qt.CursorShape.BusyCursor)

        def done(result) -> None:
            self.unsetCursor()
            if isinstance(result, Exception):
                QMessageBox.critical(self, "Resolve", str(result))
                self.refresh()
                return
            self.output = summary or result or ""
            self.finished_op = True
            self.refresh()
            if not self.current and self.op.kind is None:
                self.accept()
            elif self.current:   # the rebase / cherry-pick stopped again on the next commit
                self._set_status(f"Continued; the next commit has conflicts too. "
                                 f"{len(self.current)} file(s) to resolve.", WARN)
        self.jobs.start("final", fn, done)

    def _menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if item is None:
            return
        menu = QMenu(self)
        for b in (self.tool_btn, self.ours_btn, self.theirs_btn, self.mark_btn, self.open_btn):
            act = menu.addAction(b.text(), b.click)
            act.setEnabled(b.isEnabled())
        menu.addSeparator()
        menu.addAction("Copy path", lambda: QGuiApplication.clipboard().setText(
            "\n".join(str(self.repo.root / p) for p in self._selected())))
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def done(self, r: int) -> None:
        if self.tool_proc is not None and QMessageBox.question(
                self, "Resolve", f"{tool_label(self.tool)} is still open for {self.tool_path}. "
                "Close this window anyway? (The tool stays open.)") != QMessageBox.StandardButton.Yes:
            return
        self.jobs.shutdown()
        super().done(r)


def open_resolve(repo: Repo, parent=None) -> bool:
    """Open the resolve window if there is anything to resolve. True if something changed."""
    try:
        has_conflicts = bool(conflicts(repo))
        op = operation(repo)
    except GitError as e:
        QMessageBox.critical(parent, "Resolve", str(e))
        return False
    if not has_conflicts and op.kind is None:
        QMessageBox.information(parent, "Resolve", "There are no conflicts to resolve.")
        return False
    dlg = ResolveDialog(repo, parent)
    dlg.exec()
    if dlg.finished_op and dlg.output:
        QMessageBox.information(parent, "Resolve", dlg.output.splitlines()[-1] if len(dlg.output) > 300
                                else dlg.output)
    return True
