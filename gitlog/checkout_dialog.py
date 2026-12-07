"""Checkout and reset dialogs, opened from the log window."""

from __future__ import annotations

import html

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QGridLayout, QGroupBox, QLabel, QLineEdit,
    QMessageBox, QRadioButton, QVBoxLayout, QWidget,
)

from .git import CheckoutTarget, GitError, Repo
from .history import Commit, Ref
from .jobs import Jobs

WARN = "color: #ea580c;"


def _commit_header(c: Commit) -> QLabel:
    lbl = QLabel(f"<code>{c.sha[:10]}</code> &nbsp;{html.escape(c.subject)}")
    lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    lbl.setWordWrap(True)
    return lbl


class _GitDialog(QDialog):
    """Common bits: run one git action in the background, keep the dialog open on error."""

    def __init__(self, repo: Repo, commit: Commit, parent=None):
        super().__init__(parent)
        self.repo, self.commit = repo, commit
        self.jobs = Jobs(self)
        self.output = ""
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok_btn = self.buttons.addButton("OK", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self._go)
        self.buttons.rejected.connect(self.reject)

    def _run(self, fn, busy_text: str) -> None:
        self.ok_btn.setEnabled(False)
        self.ok_btn.setText(busy_text)
        self.setCursor(Qt.CursorShape.BusyCursor)
        self.jobs.start("action", fn, self._done)

    def _done(self, result) -> None:
        self.unsetCursor()
        self.ok_btn.setEnabled(True)
        self.ok_btn.setText(self.ok_text)
        if isinstance(result, Exception):
            QMessageBox.critical(self, self.windowTitle(), str(result))
            return
        self.output = result or ""
        self.accept()

    def done(self, r: int) -> None:
        self.jobs.shutdown()
        super().done(r)


class CheckoutDialog(_GitDialog):
    ok_text = "Checkout"

    def __init__(self, repo: Repo, commit: Commit, preselect: Ref | None = None, parent=None):
        super().__init__(repo, commit, parent)
        self.setWindowTitle("Checkout")
        self.setMinimumWidth(520)
        self.ok_btn.setText(self.ok_text)
        self.options: list[tuple[QRadioButton, callable]] = []  # radio -> builds a CheckoutTarget
        self.group = QButtonGroup(self)

        target_box = QGroupBox("Check out")
        grid = QGridLayout(target_box)
        row = 0
        default = None
        for ref in commit.refs:
            if ref.kind == "head":
                rb = QRadioButton(f"Branch  {ref.name}" + ("   (current)" if ref.current else ""))
                self._add(rb, lambda r=ref: CheckoutTarget("branch", r.name))
                grid.addWidget(rb, row, 0, 1, 2)
            elif ref.kind == "remote":
                local = ref.name.split("/", 1)[1] if "/" in ref.name else ref.name
                rb = QRadioButton(f"Remote  {ref.name}  as new local branch:")
                edit = QLineEdit(local)
                holder, note, force = self._name_feedback()
                edit.textChanged.connect(lambda _t, e=edit, n=note, f=force, rb=rb:
                                         (rb.setChecked(True), self._check_name(e, n, f)))
                rb.setProperty("force_box", force)
                self._add(rb, lambda r=ref, e=edit, f=force:
                          CheckoutTarget("remote", r.name, e.text().strip(), f.isChecked()))
                grid.addWidget(rb, row, 0)
                grid.addWidget(edit, row, 1)
                row += 1
                grid.addWidget(holder, row, 1)
                self._check_name(edit, note, force)
            elif ref.kind == "tag":
                rb = QRadioButton(f"Tag  {ref.name}   (detached HEAD)")
                self._add(rb, lambda r=ref: CheckoutTarget("tag", r.name))
                grid.addWidget(rb, row, 0, 1, 2)
            else:
                continue
            if preselect is not None and (ref.kind, ref.name) == (preselect.kind, preselect.name):
                default = rb
            elif default is None and not ref.current and preselect is None:
                default = rb
            row += 1

        rb = QRadioButton(f"This commit  {commit.sha[:10]}   (detached HEAD)")
        self._add(rb, lambda: CheckoutTarget("detached", commit.sha))
        grid.addWidget(rb, row, 0, 1, 2)
        row += 1
        default = default or rb

        new_rb = QRadioButton("New branch at this commit:")
        self.new_edit = QLineEdit()
        self.new_edit.setPlaceholderText("feature/my-branch")
        new_holder, new_note, self.new_force = self._name_feedback()
        self.new_edit.textChanged.connect(lambda _t: (new_rb.setChecked(True),
                                                      self._check_name(self.new_edit, new_note, self.new_force)))
        new_rb.setProperty("force_box", self.new_force)
        self._add(new_rb, lambda: CheckoutTarget("new", commit.sha, self.new_edit.text().strip(),
                                                 self.new_force.isChecked()))
        grid.addWidget(new_rb, row, 0)
        grid.addWidget(self.new_edit, row, 1)
        grid.addWidget(new_holder, row + 1, 1)
        default.setChecked(True)

        changes_box = QGroupBox("Local changes")
        cl = QVBoxLayout(changes_box)
        self.changes_label = QLabel("Checking for local changes…")
        cl.addWidget(self.changes_label)
        self.keep_rb = QRadioButton("Keep them (git refuses if they conflict with the target)")
        self.stash_rb = QRadioButton("Stash them first")
        self.discard_rb = QRadioButton("Discard them")
        self.discard_rb.toggled.connect(lambda on: self.discard_rb.setStyleSheet(WARN if on else ""))
        self.keep_rb.setChecked(True)
        for w in (self.keep_rb, self.stash_rb, self.discard_rb):
            cl.addWidget(w)
            w.setEnabled(False)
        self.jobs.start("changes", repo.local_change_count, self._changes_counted)

        lay = QVBoxLayout(self)
        lay.addWidget(_commit_header(commit))
        lay.addWidget(target_box)
        lay.addWidget(changes_box)
        lay.addWidget(self.buttons)

    def _add(self, rb: QRadioButton, build) -> None:
        self.group.addButton(rb)
        self.options.append((rb, build))

    def _name_feedback(self) -> tuple[QWidget, QLabel, QCheckBox]:
        """Warning label + 'recreate' checkbox shown under a new-branch name field."""
        holder = QWidget()
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        note = QLabel()
        note.setStyleSheet(WARN)
        force = QCheckBox()
        force.setStyleSheet(WARN)
        lay.addWidget(note)
        lay.addWidget(force)
        note.hide()
        force.hide()
        return holder, note, force

    def _check_name(self, edit: QLineEdit, note: QLabel, force: QCheckBox) -> None:
        name = edit.text().strip()
        msg = ""
        exists = False
        if name and not self.repo.valid_branch_name(name):
            msg = "Not a valid branch name"
        elif name and self.repo.branch_exists(name):
            exists = True
        note.setText(msg)
        note.setVisible(bool(msg))
        # Moving the branch forward to a descendant of its tip loses nothing.
        safe = exists and self.repo.is_ancestor(f"refs/heads/{name}", self.commit.sha)
        force.setProperty("safe", safe)
        if exists:
            force.setText(f"Branch '{name}' already exists: recreate it at this commit (force)")
        force.setChecked(safe)
        force.setVisible(exists)

    def _changes_counted(self, n) -> None:
        if isinstance(n, Exception):
            self.changes_label.setText(str(n))
            n = 1
        elif n == 0:
            self.changes_label.setText("No local changes.")
            return
        else:
            self.changes_label.setText(f"{n} modified file{'s' if n != 1 else ''} in the working tree.")
        for w in (self.keep_rb, self.stash_rb, self.discard_rb):
            w.setEnabled(True)

    def _force_is_safe(self) -> bool:
        for rb, _ in self.options:
            if rb.isChecked():
                f = rb.property("force_box")
                return bool(f is not None and f.property("safe"))
        return False

    def target(self) -> CheckoutTarget:
        for rb, build in self.options:
            if rb.isChecked():
                return build()
        raise GitError("Nothing selected")

    def _go(self) -> None:
        t = self.target()
        if t.force and not self._force_is_safe() and QMessageBox.warning(
                self, "Checkout", f"Branch '{t.new_branch}' will be reset to this commit. Commits only "
                "reachable from it may be lost. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        mode = "discard" if self.discard_rb.isChecked() else "stash" if self.stash_rb.isChecked() else "keep"
        if mode == "discard" and QMessageBox.warning(
                self, "Checkout", "Your uncommitted changes will be lost. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self._run(lambda: self.repo.checkout(t, mode), "Checking out…")


class ResetDialog(_GitDialog):
    ok_text = "Reset"
    MODES = [
        ("soft", "Soft", "Keep working tree and index: the undone commits' changes stay staged."),
        ("mixed", "Mixed", "Keep working tree, reset index: the changes stay, unstaged."),
        ("hard", "Hard", "Reset working tree and index: all changes since the commit are discarded."),
    ]

    def __init__(self, repo: Repo, commit: Commit, current_branch: str, parent=None):
        super().__init__(repo, commit, parent)
        self.setWindowTitle("Reset")
        self.setMinimumWidth(520)
        self.ok_btn.setText(self.ok_text)

        what = QLabel(f"Move <b>{html.escape(current_branch)}</b> to:")
        self.info = QLabel("")
        self.info.setWordWrap(True)
        box = QGroupBox("Reset type")
        bl = QVBoxLayout(box)
        self.radios = {}
        for key, name, desc in self.MODES:
            rb = QRadioButton(name)
            d = QLabel(desc)
            d.setWordWrap(True)
            d.setContentsMargins(24, 0, 0, 6)
            d.setStyleSheet("color: gray;")
            bl.addWidget(rb)
            bl.addWidget(d)
            self.radios[key] = rb
        self.radios["mixed"].setChecked(True)
        self.radios["hard"].toggled.connect(lambda on: self.radios["hard"].setStyleSheet(WARN if on else ""))

        lay = QVBoxLayout(self)
        lay.addWidget(what)
        lay.addWidget(_commit_header(commit))
        lay.addWidget(self.info)
        lay.addWidget(box)
        lay.addWidget(self.buttons)

        sha = commit.sha
        self.jobs.start("info", lambda: (repo.count_commits(f"{sha}..HEAD"), repo.is_ancestor(sha, "HEAD")),
                        self._info)

    def _info(self, r) -> None:
        if isinstance(r, Exception):
            return
        dropped, ancestor = r
        parts = []
        if dropped:
            parts.append(f"{dropped} commit{'s' if dropped != 1 else ''} will no longer be on this branch.")
        if not ancestor:
            parts.append("The commit is not in the current branch's history: the branch will jump to it.")
        self.info.setText(" ".join(parts))
        self.info.setStyleSheet(WARN if parts else "")

    def _go(self) -> None:
        mode = next(k for k, rb in self.radios.items() if rb.isChecked())
        if mode == "hard" and QMessageBox.warning(
                self, "Reset", "A hard reset discards all uncommitted changes. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        sha = self.commit.sha
        self._run(lambda: self.repo.reset(sha, mode), "Resetting…")
