"""TortoiseGit-style commit dialog."""

from __future__ import annotations

import hashlib
import subprocess

from PyQt6.QtCore import QSettings, Qt, QTimer
from PyQt6.QtGui import QColor, QFontDatabase, QGuiApplication, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QToolButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .diff_view import DiffDialog, open_in_difftool
from .difftool import find_tool, tool_label, worktree_args
from .git import FileChange, GitError, Repo
from .jobs import Jobs
from .style import STATUS_COLORS

COL_PATH, COL_STATUS, COL_ADD, COL_DEL = range(4)
MAX_RECENT = 25
SUBJECT_LIMIT = 72



class ChangeItem(QTreeWidgetItem):
    def __init__(self, change: FileChange):
        super().__init__()
        self.change = change
        path = change.path if not change.orig_path else f"{change.path}  ←  {change.orig_path}"
        self.setText(COL_PATH, path)
        self.setToolTip(COL_PATH, path)
        self.setText(COL_STATUS, change.status)
        status_color = QColor(STATUS_COLORS.get(change.status, "#808080"))
        self.setForeground(COL_PATH, status_color)
        self.setForeground(COL_STATUS, status_color)
        self.setText(COL_ADD, "bin" if change.added is None else f"+{change.added}")
        self.setText(COL_DEL, "bin" if change.removed is None else f"−{change.removed}")
        grey = QColor("#9ca3af")
        self.setForeground(COL_ADD, QColor("#16a34a") if change.added else grey)
        self.setForeground(COL_DEL, QColor("#dc2626") if change.removed else grey)
        for col in (COL_ADD, COL_DEL):
            self.setTextAlignment(col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setFlags(self.flags() | Qt.ItemFlag.ItemIsUserCheckable)

    def __lt__(self, other: "ChangeItem") -> bool:  # numeric sort for the delta columns
        col = self.treeWidget().sortColumn() if self.treeWidget() else COL_PATH
        if col == COL_ADD:
            return (self.change.added or -1) < (other.change.added or -1)
        if col == COL_DEL:
            return (self.change.removed or -1) < (other.change.removed or -1)
        return self.text(col).lower() < other.text(col).lower()

    @property
    def checked(self) -> bool:
        return self.checkState(COL_PATH) == Qt.CheckState.Checked


class CommitDialog(QDialog):
    def __init__(self, repo: Repo, pathspecs: list[str]):
        super().__init__()
        self.repo = repo
        self.pathspecs = [p for p in pathspecs if p != "."]
        self.settings = QSettings("gitlog", "gitlog")
        self._repo_key = hashlib.sha1(str(repo.root).encode()).hexdigest()[:16]
        self._first_load = True
        self._updating = False
        self._loading = False
        self.jobs = Jobs(self)

        scope = repo.root.name + ("" if not self.pathspecs else " / " + ", ".join(self.pathspecs))
        self.setWindowTitle(f"Commit - {scope}")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint)
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint)

        self._build_ui()
        self._restore_state()
        self.refresh()
        QTimer.singleShot(0, self.message.setFocus)

    # ---- UI ----------------------------------------------------------------
    def _build_ui(self) -> None:
        # branch row
        self.branch_label = QLabel()
        self.new_branch_cb = QCheckBox("New branch:")
        self.new_branch_edit = QLineEdit()
        self.new_branch_edit.setPlaceholderText("feature/my-branch")
        self.new_branch_edit.setEnabled(False)
        self.new_branch_cb.toggled.connect(self._on_new_branch_toggled)
        self.new_branch_edit.textChanged.connect(self._validate_branch)
        branch_row = QHBoxLayout()
        branch_row.addWidget(QLabel("Commit to:"))
        branch_row.addWidget(self.branch_label)
        branch_row.addStretch(1)
        branch_row.addWidget(self.new_branch_cb)
        branch_row.addWidget(self.new_branch_edit, 1)

        self.merge_label = QLabel()
        self.merge_label.setStyleSheet("color: #ea580c;")
        self.merge_label.setWordWrap(True)
        self.merge_label.hide()

        # message
        self.message = QPlainTextEdit()
        self.message.setPlaceholderText("Commit message  (Ctrl+Enter to commit)")
        self.message.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.message.textChanged.connect(self._update_subject_info)
        self.recent_btn = QToolButton()
        self.recent_btn.setText("Recent messages")
        self.recent_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.recent_btn.setMenu(QMenu(self.recent_btn))
        self.recent_btn.menu().aboutToShow.connect(self._fill_recent_menu)
        self.amend_cb = QCheckBox("Amend last commit")
        self.amend_cb.toggled.connect(self._on_amend_toggled)
        self.subject_info = QLabel()
        msg_tools = QHBoxLayout()
        msg_tools.addWidget(QLabel("<b>Message</b>"))
        msg_tools.addStretch(1)
        msg_tools.addWidget(self.subject_info)
        msg_tools.addWidget(self.amend_cb)
        msg_tools.addWidget(self.recent_btn)
        msg_box = QWidget()
        mlay = QVBoxLayout(msg_box)
        mlay.setContentsMargins(0, 0, 0, 0)
        mlay.addLayout(msg_tools)
        mlay.addWidget(self.message)

        # files
        self.all_cb = QCheckBox("All")
        self.all_cb.setTristate(True)
        self.all_cb.clicked.connect(self._on_all_clicked)
        self.whole_cb = QCheckBox("Whole project")
        self.whole_cb.setToolTip("Unchecked: only changes in the selected file(s)/folder(s)")
        self.whole_cb.setChecked(True)
        if not self.pathspecs:
            self.whole_cb.setEnabled(False)
        self.whole_cb.toggled.connect(lambda _: self.refresh())
        self.untracked_cb = QCheckBox("Show unversioned files")
        self.untracked_cb.toggled.connect(lambda _: self.refresh())
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setToolTip("F5")
        refresh_btn.clicked.connect(self.refresh)
        files_tools = QHBoxLayout()
        files_tools.addWidget(QLabel("<b>Changes</b>"))
        files_tools.addSpacing(12)
        files_tools.addWidget(self.all_cb)
        files_tools.addStretch(1)
        files_tools.addWidget(self.whole_cb)
        files_tools.addWidget(self.untracked_cb)
        files_tools.addWidget(refresh_btn)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Path", "Status", "Added", "Removed"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(COL_PATH, Qt.SortOrder.AscendingOrder)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.tree.itemDoubleClicked.connect(lambda it, _c: self._open_diff(it))
        self.tree.itemChanged.connect(self._on_item_changed)
        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(COL_PATH, QHeaderView.ResizeMode.Stretch)
        for col in (COL_STATUS, COL_ADD, COL_DEL):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)

        self.summary = QLabel()
        files_box = QWidget()
        flay = QVBoxLayout(files_box)
        flay.setContentsMargins(0, 0, 0, 0)
        flay.addLayout(files_tools)
        flay.addWidget(self.tree)
        flay.addWidget(self.summary)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(msg_box)
        self.splitter.addWidget(files_box)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setChildrenCollapsible(False)

        # buttons
        self.commit_btn = QPushButton("Commit")
        self.commit_btn.setDefault(False)
        self.commit_btn.setAutoDefault(False)
        self.commit_btn.clicked.connect(self.do_commit)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setAutoDefault(False)
        cancel_btn.clicked.connect(self.reject)
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(self.commit_btn)
        btns.addWidget(cancel_btn)

        lay = QVBoxLayout(self)
        lay.addLayout(branch_row)
        lay.addWidget(self.merge_label)
        lay.addWidget(self.splitter, 1)
        lay.addLayout(btns)

        for seq in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(seq), self, self.do_commit)
        QShortcut(QKeySequence(Qt.Key.Key_F5), self, self.refresh)

    # ---- data --------------------------------------------------------------
    def refresh(self) -> None:
        """Scan the working tree in the background; the dialog stays usable meanwhile."""
        self._loading = True
        self.commit_btn.setEnabled(False)
        self.summary.setText("Scanning for changes…")
        untracked = self.untracked_cb.isChecked()
        specs = [] if self.whole_cb.isChecked() else self.pathspecs

        def scan():
            return (self.repo.current_branch(), self.repo.merge_in_progress(),
                    self.repo.changes(specs, untracked=untracked))
        self.jobs.start("status", scan, self._scanned)

    def _scanned(self, result) -> None:
        self._loading = False
        self.commit_btn.setEnabled(True)
        if isinstance(result, Exception):
            self.summary.setText("")
            QMessageBox.critical(self, "Git error", str(result))
            return
        branch, merging, changes = result
        self.branch_label.setText(f"<b>{branch}</b>")
        self.merge_label.setText("A merge is in progress: all staged changes plus the "
                                 "selected files will be committed.")
        self.merge_label.setVisible(merging)

        previously = {it.change.path: it.checked for it in self._items()}
        self._updating = True
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        for ch in changes:
            item = ChangeItem(ch)
            if ch.path in previously:
                on = previously[ch.path]
            else:  # default like TortoiseGit: versioned changes checked, the rest not
                on = not ch.untracked and not ch.conflicted
            item.setCheckState(COL_PATH, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            self.tree.addTopLevelItem(item)
        self.tree.setSortingEnabled(True)
        self._updating = False
        self._update_summary()

        if self._first_load:
            self._first_load = False
            pending = self.repo.pending_message()
            if pending and not self.message.toPlainText().strip():
                self.message.setPlainText(pending)

    def _items(self) -> list[ChangeItem]:
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def _checked(self) -> list[FileChange]:
        return [it.change for it in self._items() if it.checked]

    # ---- reactions ---------------------------------------------------------
    def _on_item_changed(self, _item, column: int) -> None:
        if column == COL_PATH and not self._updating:
            self._update_summary()

    def _update_summary(self) -> None:
        items = self._items()
        sel = [it.change for it in items if it.checked]
        add = sum(c.added or 0 for c in sel)
        rem = sum(c.removed or 0 for c in sel)
        total_add = sum(it.change.added or 0 for it in items)
        total_rem = sum(it.change.removed or 0 for it in items)
        if not items:
            self.summary.setText("No changes." if self.whole_cb.isChecked() or not self.pathspecs else "No changes in the selected path(s).")
        else:
            self.summary.setText(
                f"{len(sel)} of {len(items)} files selected,  "
                f"<span style='color:#16a34a'>+{add}</span>  "
                f"<span style='color:#dc2626'>−{rem}</span>"
                f"&nbsp;&nbsp;·&nbsp;&nbsp;total in list:  "
                f"<span style='color:#16a34a'>+{total_add}</span>  "
                f"<span style='color:#dc2626'>−{total_rem}</span>")
        self.all_cb.setCheckState(
            Qt.CheckState.Unchecked if not sel else
            Qt.CheckState.Checked if len(sel) == len(items) else Qt.CheckState.PartiallyChecked)

    def _on_all_clicked(self) -> None:
        # tristate checkbox: clicking from partial goes to checked; treat "partial" as "check all"
        state = self.all_cb.checkState()
        on = state != Qt.CheckState.Unchecked
        self._set_checked(self._items(), on)

    def _set_checked(self, items, on: bool) -> None:
        self._updating = True
        for it in items:
            it.setCheckState(COL_PATH, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        self._updating = False
        self._update_summary()

    def _update_subject_info(self) -> None:
        subject = self.message.toPlainText().split("\n", 1)[0]
        n = len(subject)
        color = "#ea580c" if n > SUBJECT_LIMIT else "#808080"
        self.subject_info.setText(f"<span style='color:{color}'>subject {n}/{SUBJECT_LIMIT}</span>" if n else "")

    def _on_new_branch_toggled(self, on: bool) -> None:
        self.new_branch_edit.setEnabled(on)
        if on:
            self.new_branch_edit.setFocus()
        self._validate_branch()

    def _validate_branch(self) -> None:
        name = self.new_branch_edit.text().strip()
        bad = self.new_branch_cb.isChecked() and bool(name) and (
            not self.repo.valid_branch_name(name) or self.repo.branch_exists(name))
        self.new_branch_edit.setStyleSheet("color: #dc2626;" if bad else "")
        self.new_branch_edit.setToolTip("Invalid or existing branch name" if bad else "")

    def _on_amend_toggled(self, on: bool) -> None:
        last = self.repo.last_message()
        current = self.message.toPlainText().strip()
        if on and not current:
            self.message.setPlainText(last)
        elif not on and current == last:
            self.message.clear()

    def _fill_recent_menu(self) -> None:
        menu = self.recent_btn.menu()
        menu.clear()
        recent = self._recent()
        if not recent:
            menu.addAction("(none)").setEnabled(False)
        for msg in recent:
            first = msg.split("\n", 1)[0]
            act = menu.addAction(first if len(first) <= 80 else first[:77] + "…")
            act.setToolTip(msg)
            act.triggered.connect(lambda _=False, m=msg: self.message.setPlainText(m))

    # ---- context menu / diff ----------------------------------------------
    def _context_menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        selected = self.tree.selectedItems()
        menu = QMenu(self)
        if item:
            tool = find_tool(self.repo)
            if tool:
                many = [it for it in selected if not it.change.untracked] if len(selected) > 1 else []
                if len(many) > 1:
                    menu.addAction(f"Diff {len(many)} selected files in {tool_label(tool)}",
                                   lambda: self._external_diff(many))
                else:
                    menu.addAction(f"Diff in {tool_label(tool)}", lambda: self._external_diff([item]))
            menu.addAction("Show diff (built-in)", lambda: self._show_diff(item))
            menu.addAction("Open file", lambda: self._open(self.repo.root / item.change.path))
            menu.addAction("Open containing folder",
                           lambda: self._open((self.repo.root / item.change.path).parent))
            menu.addAction("Copy path", lambda: QGuiApplication.clipboard().setText(
                "\n".join(str(self.repo.root / it.change.path) for it in selected or [item])))
            menu.addSeparator()
            targets = selected or [item]
            tracked = [it for it in targets if not it.change.untracked and not it.change.conflicted]
            # a path ending in "/" is a nested repository: not something to delete from here
            unversioned = [it for it in targets
                           if it.change.untracked and not it.change.path.endswith("/")]
            if tracked:
                menu.addAction(
                    "Discard changes…" if len(tracked) == 1 else f"Discard changes in {len(tracked)} files…",
                    lambda: self._discard(tracked))
            if unversioned:
                menu.addAction(
                    "Delete unversioned file…" if len(unversioned) == 1 else
                    f"Delete {len(unversioned)} unversioned files…",
                    lambda: self._delete_unversioned(unversioned))
            if tracked or unversioned:
                menu.addSeparator()
        if selected:
            menu.addAction("Check selected", lambda: self._set_checked(selected, True))
            menu.addAction("Uncheck selected", lambda: self._set_checked(selected, False))
        menu.addAction("Check all", lambda: self._set_checked(self._items(), True))
        menu.addAction("Uncheck all", lambda: self._set_checked(self._items(), False))
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    # ---- discard / delete --------------------------------------------------
    def _discard(self, items: list[ChangeItem]) -> None:
        changes = [it.change for it in items]
        text = "Discard all changes in these files? This can't be undone."
        if any(c.status in ("Added", "Copied") for c in changes):
            text += "\nNewly added files are kept on disk and become unversioned."
        if not self._confirm("Discard changes", text, changes, "Discard"):
            return
        # a file that becomes unversioned must not stay checked for commit
        self._set_checked([it for it in items if it.change.status in ("Added", "Copied")], False)
        try:
            self.repo.discard(changes)
        except GitError as e:
            QMessageBox.critical(self, "Discard failed", str(e))
        self.refresh()

    def _delete_unversioned(self, items: list[ChangeItem]) -> None:
        changes = [it.change for it in items]
        if not self._confirm("Delete unversioned files",
                             "Permanently delete these files? This can't be undone.", changes, "Delete"):
            return
        try:
            self.repo.delete_untracked(changes)
        except GitError as e:
            QMessageBox.critical(self, "Delete failed", str(e))
        self.refresh()

    def _confirm(self, title: str, text: str, changes: list[FileChange], verb: str) -> bool:
        names = [c.path for c in changes[:15]]
        if len(changes) > len(names):
            names.append(f"… and {len(changes) - len(names)} more")
        box = QMessageBox(QMessageBox.Icon.Warning, title, text + "\n\n" + "\n".join(names), parent=self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        yes = box.addButton(verb, QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
        box.exec()
        return box.clickedButton() is yes

    def _open_diff(self, item: ChangeItem) -> None:
        """Double-click: the external diff tool if there is one, else the built-in viewer."""
        if not self._external_diff([item]):
            self._show_diff(item)

    def _external_diff(self, items: list[ChangeItem]) -> bool:
        if len(items) == 1:
            ch = items[0].change
            args = worktree_args(self.repo, ch.commit_paths(), untracked=ch.untracked)
        else:
            args = worktree_args(self.repo, [p for it in items for p in it.change.commit_paths()], dir_diff=True)

        def failed(msg: str) -> None:
            QMessageBox.warning(self, "Diff tool", f"The external diff tool failed:\n\n{msg}")
            if len(items) == 1:
                self._show_diff(items[0])
        return open_in_difftool(self, self.repo, args, failed)

    def _show_diff(self, item: ChangeItem) -> None:
        try:
            text = self.repo.diff_text(item.change)
        except GitError as e:
            QMessageBox.critical(self, "Git error", str(e))
            return
        DiffDialog(item.change.path, text, self).show()

    def _open(self, path) -> None:
        subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ---- commit ------------------------------------------------------------
    def do_commit(self) -> None:
        if self._loading:
            return
        msg = self.message.toPlainText().strip()
        changes = self._checked()
        amend = self.amend_cb.isChecked()
        branch = self.new_branch_edit.text().strip() if self.new_branch_cb.isChecked() else None

        if not msg:
            QMessageBox.warning(self, "Commit", "Please enter a commit message.")
            self.message.setFocus()
            return
        if not changes and not amend:
            QMessageBox.warning(self, "Commit", "No files are selected.")
            return
        if self.new_branch_cb.isChecked() and not branch:
            QMessageBox.warning(self, "Commit", "Please enter a name for the new branch.")
            self.new_branch_edit.setFocus()
            return
        conflicted = [c.path for c in changes if c.conflicted]
        if conflicted and QMessageBox.question(
                self, "Commit", "These files are marked as conflicted and will be committed as "
                "resolved:\n\n" + "\n".join(conflicted) + "\n\nContinue?") != QMessageBox.StandardButton.Yes:
            return

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            output = self.repo.commit(msg, changes, amend=amend, new_branch=branch)
        except GitError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Commit failed", str(e))
            self.refresh()  # e.g. the branch may have been created already
            return
        QApplication.restoreOverrideCursor()

        self._remember_message(msg)
        self.settings.remove(f"drafts/{self._repo_key}")
        self._committed = True
        box = QMessageBox(QMessageBox.Icon.Information, "Commit", output or "Committed.", parent=self)
        push_btn = box.addButton("Push…", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is push_btn:
            from .remote_dialogs import run_remote_op
            run_remote_op("push", self.repo, self)
        self.accept()

    # ---- persistence -------------------------------------------------------
    def _recent(self) -> list[str]:
        val = self.settings.value("recentMessages", [])
        return [val] if isinstance(val, str) else list(val or [])

    def _remember_message(self, msg: str) -> None:
        recent = [m for m in self._recent() if m != msg]
        self.settings.setValue("recentMessages", [msg, *recent][:MAX_RECENT])

    def _restore_state(self) -> None:
        geo = self.settings.value("commit/geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        else:
            self.resize(900, 700)
        split = self.settings.value("commit/splitter")
        if split is not None:
            self.splitter.restoreState(split)
        self.untracked_cb.blockSignals(True)
        self.untracked_cb.setChecked(self.settings.value("commit/showUntracked", True, type=bool))
        self.untracked_cb.blockSignals(False)
        draft = self.settings.value(f"drafts/{self._repo_key}", "")
        if draft:
            self.message.setPlainText(draft)

    def done(self, result: int) -> None:
        self.jobs.shutdown()   # don't leave a slow `git status` running after closing
        self.settings.setValue("commit/geometry", self.saveGeometry())
        self.settings.setValue("commit/splitter", self.splitter.saveState())
        self.settings.setValue("commit/showUntracked", self.untracked_cb.isChecked())
        if not getattr(self, "_committed", False):
            draft = self.message.toPlainText().strip()
            if draft and draft != self.repo.last_message():
                self.settings.setValue(f"drafts/{self._repo_key}", draft)
            else:
                self.settings.remove(f"drafts/{self._repo_key}")
        super().done(result)
