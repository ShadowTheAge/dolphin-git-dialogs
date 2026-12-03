"""Fetch / pull / push: an options dialog, then a progress window showing git's live output."""

from __future__ import annotations

import os
import shlex
import shutil

from PyQt6.QtCore import QProcess, QProcessEnvironment, Qt
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QMessageBox, QPlainTextEdit, QRadioButton, QVBoxLayout, QWidget,
)

from .git import _ENV, GitError, Repo
from .remote_ops import fetch_args, pull_args, push_args

WARN = "color: #ea580c;"
OK = "color: #16a34a;"
FAIL = "color: #dc2626;"


def git_env() -> QProcessEnvironment:
    """Environment for network commands: password/passphrase prompts go to a GUI askpass."""
    env = QProcessEnvironment()
    for k, v in _ENV.items():
        env.insert(k, v)
    askpass = os.environ.get("SSH_ASKPASS") or shutil.which("ksshaskpass") or shutil.which("ssh-askpass")
    if askpass:
        env.insert("SSH_ASKPASS", askpass)
        env.insert("SSH_ASKPASS_REQUIRE", "prefer")   # use it even when started from a terminal
        if not os.environ.get("GIT_ASKPASS"):
            env.insert("GIT_ASKPASS", askpass)         # https username / password
    return env


# ------------------------------------------------------------------ progress --
class ProgressDialog(QDialog):
    def __init__(self, repo: Repo, title: str, args: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(720, 420)
        self.succeeded = False
        self._lines: list[str] = []
        self._partial = ""

        cmd = QLabel(f"<code>$ git {shlex.join(args)}</code>")
        cmd.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        cmd.setWordWrap(True)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.status = QLabel("Running…")
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addWidget(cmd)
        lay.addWidget(self.log, 1)
        row = QHBoxLayout()
        row.addWidget(self.status, 1)
        row.addWidget(self.buttons)
        lay.addLayout(row)

        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.setProcessEnvironment(git_env())
        self.proc.setWorkingDirectory(str(repo.root))
        self.proc.setStandardInputFile(QProcess.nullDevice())
        self.proc.readyRead.connect(self._read)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._error)
        self.proc.start("git", ["-c", "core.quotepath=false", *args])

    def _read(self) -> None:
        text = bytes(self.proc.readAll()).decode(errors="replace")
        parts = text.split("\n")
        for i, part in enumerate(parts):
            if "\r" in part:      # progress updates rewrite the current line
                segs = [s for s in part.split("\r") if s]
                self._partial = segs[-1] if segs else self._partial
            else:
                self._partial += part
            if i < len(parts) - 1:
                self._lines.append(self._partial)
                self._partial = ""
        self.log.setPlainText("\n".join(self._lines + ([self._partial] if self._partial else [])))
        sb = self.log.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _finished(self, code: int, status) -> None:
        self._read()
        killed = status == QProcess.ExitStatus.CrashExit
        self.succeeded = code == 0 and not killed
        out = "\n".join(self._lines)
        if killed:
            self.status.setText("Cancelled.")
            self.status.setStyleSheet(FAIL)
        elif "Applying autostash resulted in conflicts" in out:
            # git exits 0 here, but the working tree has conflicts the user must deal with
            self.status.setText("Done, but your local changes conflicted when re-applied: resolve the "
                                "conflicted files (your changes are also kept in the stash).")
            self.status.setStyleSheet(WARN)
        elif self.succeeded:
            self.status.setText("Done.")
            self.status.setStyleSheet(OK)
        elif "CONFLICT" in out or "could not apply" in out:
            self.status.setText("Stopped on conflicts: resolve them, then commit (or continue the rebase), "
                                "or abort.")
            self.status.setStyleSheet(FAIL)
        elif "(stale info)" in out:
            self.status.setText("Rejected: the remote changed since your last fetch. Fetch, review, then push again.")
            self.status.setStyleSheet(FAIL)
        elif "[rejected]" in out:
            self.status.setText("Rejected: the remote has commits you don't have. Pull first, or force-push.")
            self.status.setStyleSheet(FAIL)
        else:
            self.status.setText(f"Failed (exit code {code}).")
            self.status.setStyleSheet(FAIL)
        self.status.setWordWrap(True)
        self.buttons.clear()
        close = self.buttons.addButton(QDialogButtonBox.StandardButton.Close)
        close.setDefault(True)
        close.setFocus()

    def _error(self, err) -> None:
        if err == QProcess.ProcessError.FailedToStart:
            self.status.setText("Could not start git.")
            self.status.setStyleSheet(FAIL)

    def reject(self) -> None:
        if self.proc.state() != QProcess.ProcessState.NotRunning:
            self.proc.kill()      # Cancel / Esc / window close: stop git
            self.proc.waitForFinished(3000)
        super().reject()


# ------------------------------------------------------------------- options --
class _OptionsDialog(QDialog):
    def __init__(self, repo: Repo, title: str, ok_text: str, parent=None):
        super().__init__(parent)
        self.repo = repo
        self.setWindowTitle(title)
        self.setMinimumWidth(480)
        self.form = QFormLayout()
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok_btn = self.buttons.addButton(ok_text, QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok_btn.setDefault(True)
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)
        self.lay = QVBoxLayout(self)
        self.lay.addLayout(self.form)

    def finish_layout(self) -> None:
        self.lay.addStretch(1)
        self.lay.addWidget(self.buttons)

    def _accept(self) -> None:
        self.accept()

    def remote_combo(self, default: str | None, all_option: bool = False) -> QComboBox:
        cb = QComboBox()
        if all_option:
            cb.addItem("All remotes", None)
        for r in self.repo.remotes():
            cb.addItem(r, r)
        idx = cb.findData(default)
        cb.setCurrentIndex(max(idx, 0))
        return cb


class FetchDialog(_OptionsDialog):
    def __init__(self, repo: Repo, parent=None):
        super().__init__(repo, "Fetch", "Fetch", parent)
        remotes = repo.remotes()
        self.remote = self.remote_combo("origin" if "origin" in remotes and len(remotes) == 1 else None,
                                        all_option=len(remotes) > 1)
        self.prune = QCheckBox("Prune: remove remote branches that were deleted on the remote")
        self.prune.setChecked(True)
        self.tags = QCheckBox("Fetch all tags")
        self.form.addRow("Remote:", self.remote)
        self.form.addRow("", self.prune)
        self.form.addRow("", self.tags)
        self.finish_layout()

    def args(self) -> list[str]:
        return fetch_args(self.remote.currentData(), self.prune.isChecked(), self.tags.isChecked())


class PullDialog(_OptionsDialog):
    def __init__(self, repo: Repo, branch: str, parent=None):
        super().__init__(repo, "Pull", "Pull", parent)
        self.local = branch
        up = repo.upstream(branch)
        remotes = repo.remotes()
        self.remote = self.remote_combo(up[0] if up else ("origin" if "origin" in remotes else None))
        self.branch = QComboBox()
        self.branch.setEditable(True)
        self.remote.currentIndexChanged.connect(lambda _: self._fill_branches())
        self._default_branch = up[1] if up else branch
        self._fill_branches()

        modes = QWidget()
        ml = QVBoxLayout(modes)
        ml.setContentsMargins(0, 0, 0, 0)
        self.modes = {}
        for key, text in (("merge", "Merge (creates a merge commit if the histories diverged)"),
                          ("rebase", "Rebase (replays your local commits on top)"),
                          ("ff-only", "Fast-forward only (fails if the histories diverged)")):
            rb = QRadioButton(text)
            ml.addWidget(rb)
            self.modes[key] = rb
        self.modes[repo.pull_default_mode()].setChecked(True)
        self.autostash = QCheckBox("Stash local changes first and re-apply them afterwards")
        self.autostash.setChecked(True)

        self.form.addRow("Into:", QLabel(f"<b>{branch}</b>"))
        self.form.addRow("Remote:", self.remote)
        self.form.addRow("Remote branch:", self.branch)
        self.form.addRow("Integrate:", modes)
        self.form.addRow("", self.autostash)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.form.addRow("", self.info)
        self.branch.currentTextChanged.connect(lambda _: self._update_info())
        self._update_info()
        self.finish_layout()

    def _fill_branches(self) -> None:
        current = self.branch.currentText() or self._default_branch
        self.branch.clear()
        names = self.repo.remote_branches(self.remote.currentData())
        self.branch.addItems(names)
        self.branch.setCurrentText(current if current in names or not names else
                                   (self._default_branch if self._default_branch in names else names[0]))

    def _update_info(self) -> None:
        ab = self.repo.ahead_behind(self.local, f"refs/remotes/{self.remote.currentData()}/{self.branch.currentText()}")
        if ab is None:
            self.info.setText("")
            return
        ahead, behind = ab
        self.info.setText(f"As of the last fetch: {behind} commit(s) to pull, {ahead} local commit(s) not on the remote."
                          + (" The histories have diverged." if ahead and behind else ""))
        self.info.setStyleSheet(WARN if ahead and behind else "color: gray;")

    def args(self) -> list[str]:
        mode = next(k for k, rb in self.modes.items() if rb.isChecked())
        return pull_args(self.remote.currentData(), self.branch.currentText().strip() or None,
                         mode, self.autostash.isChecked())


class PushDialog(_OptionsDialog):
    def __init__(self, repo: Repo, branch: str | None, parent=None):
        super().__init__(repo, "Push", "Push", parent)
        self.local = QComboBox()
        if branch is None:
            self.local.addItem("HEAD (detached)", "HEAD")
        for b in repo.local_branches():
            self.local.addItem(b, b)
        self.local.setCurrentIndex(max(self.local.findData(branch or "HEAD"), 0))
        remotes = repo.remotes()
        self.remote = self.remote_combo("origin" if "origin" in remotes else None)
        self.branch = QComboBox()
        self.branch.setEditable(True)
        self.set_upstream = QCheckBox("Set as upstream (track this remote branch)")
        self.force = QCheckBox("Force (with lease: refuses if someone else pushed meanwhile)")
        self.force.toggled.connect(lambda on: self.force.setStyleSheet(WARN if on else ""))
        self.tags = QCheckBox("Also push all tags")
        self.info = QLabel()
        self.info.setWordWrap(True)

        self.form.addRow("Local branch:", self.local)
        self.form.addRow("Remote:", self.remote)
        self.form.addRow("Remote branch:", self.branch)
        self.form.addRow("", self.set_upstream)
        self.form.addRow("", self.force)
        self.form.addRow("", self.tags)
        self.form.addRow("", self.info)
        self.local.currentIndexChanged.connect(lambda _: self._defaults())
        self.remote.currentIndexChanged.connect(lambda _: self._defaults())
        self.branch.currentTextChanged.connect(lambda _: self._update_info())
        self._defaults()
        self.finish_layout()

    def _defaults(self) -> None:
        local = self.local.currentData()
        remote = self.remote.currentData()
        up = self.repo.upstream(local) if local != "HEAD" else None
        names = self.repo.remote_branches(remote)
        self.branch.blockSignals(True)
        self.branch.clear()
        self.branch.addItems(names)
        if up and up[0] == remote:
            self.branch.setCurrentText(up[1])
        else:
            self.branch.setCurrentText("" if local == "HEAD" else local)
        self.branch.blockSignals(False)
        self.set_upstream.setChecked(local != "HEAD" and up is None)
        self.set_upstream.setEnabled(local != "HEAD")
        self._update_info()

    def _update_info(self) -> None:
        local, remote, rb = self.local.currentData(), self.remote.currentData(), self.branch.currentText().strip()
        if not rb:
            self.info.setText("Enter the remote branch name.")
            self.info.setStyleSheet(WARN)
            return
        if rb not in self.repo.remote_branches(remote):
            self.info.setText(f"'{rb}' will be created on {remote}.")
            self.info.setStyleSheet("color: gray;")
            return
        ab = self.repo.ahead_behind(local, f"refs/remotes/{remote}/{rb}")
        if ab is None:
            self.info.setText("")
            return
        ahead, behind = ab
        msg = f"{ahead} commit(s) to push."
        if behind:
            msg += (f" The remote has {behind} commit(s) you don't have: pull first, "
                    "or force-push to overwrite them.")
        self.info.setText(msg)
        self.info.setStyleSheet(WARN if behind else "color: gray;")

    def _accept(self) -> None:
        if not self.branch.currentText().strip():
            self.branch.setFocus()
            return
        if self.force.isChecked() and QMessageBox.warning(
                self, "Push", "Force-push can overwrite commits on the remote. Continue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.accept()

    def args(self) -> list[str]:
        return push_args(self.remote.currentData(), self.local.currentData(), self.branch.currentText().strip(),
                         self.set_upstream.isChecked(), self.force.isChecked(), self.tags.isChecked())


# ---------------------------------------------------------------- entry point --
def run_remote_op(kind: str, repo: Repo, parent=None) -> bool:
    """Show the options for fetch/pull/push and run it with progress. True if git ran (the repo may
    have changed even when it failed, e.g. a pull that stopped on a conflict)."""
    try:
        if not repo.remotes():
            QMessageBox.information(parent, kind.title(), "This repository has no remotes configured.")
            return False
        branch = repo.git("branch", "--show-current").strip() or None
        if kind == "fetch":
            dlg = FetchDialog(repo, parent)
        elif kind == "pull":
            if branch is None:
                QMessageBox.information(parent, "Pull", "HEAD is detached: check out a branch to pull into.")
                return False
            dlg = PullDialog(repo, branch, parent)
        else:
            dlg = PushDialog(repo, branch, parent)
    except GitError as e:
        QMessageBox.critical(parent, kind.title(), str(e))
        return False
    if not dlg.exec():
        return False
    prog = ProgressDialog(repo, kind.title(), dlg.args(), parent)
    prog.exec()
    if kind == "pull" and not prog.succeeded:
        from .merge import conflicts
        try:
            stopped = bool(conflicts(repo))
        except GitError:
            stopped = False
        if stopped:
            from .merge_dialog import open_resolve
            open_resolve(repo, parent)
    return True
