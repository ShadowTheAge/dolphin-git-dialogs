"""A simple read-only unified diff viewer with coloured lines."""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QFontDatabase, QKeySequence, QShortcut, QSyntaxHighlighter, QTextCharFormat
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QPlainTextEdit, QVBoxLayout


def _fmt(fg: str | None = None, bg: str | None = None, bold: bool = False) -> QTextCharFormat:
    f = QTextCharFormat()
    if fg:
        f.setForeground(QColor(fg))
    if bg:
        c = QColor(bg)
        c.setAlpha(60)
        f.setBackground(c)
    if bold:
        f.setFontWeight(700)
    return f


class DiffHighlighter(QSyntaxHighlighter):
    ADD = _fmt(bg="#2ea043")
    DEL = _fmt(bg="#f85149")
    HUNK = _fmt(fg="#3b82f6")
    META = _fmt(bold=True)

    def highlightBlock(self, text: str) -> None:
        if text.startswith(("+++", "---", "diff ", "index ", "new file", "deleted file",
                            "similarity", "rename ", "old mode", "new mode", "Binary files")):
            fmt = self.META
        elif text.startswith("+"):
            fmt = self.ADD
        elif text.startswith("-"):
            fmt = self.DEL
        elif text.startswith("@@"):
            fmt = self.HUNK
        else:
            return
        self.setFormat(0, max(len(text), 1), fmt)


class DiffView(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self._hl = DiffHighlighter(self.document())

    def set_diff(self, diff: str) -> None:
        self.setPlainText(diff or "(no textual changes)")


class DiffDialog(QDialog):
    def __init__(self, title: str, diff: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Diff - {title}")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(1000, 700)

        view = DiffView(self)
        view.set_diff(diff)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.close)

        lay = QVBoxLayout(self)
        lay.addWidget(view)
        lay.addWidget(buttons)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.close)


def open_in_difftool(parent, repo, args: list[str], on_fail) -> bool:
    """Open a diff in the external tool (see difftool.py). Returns False when no tool is
    available, so the caller can fall back to the built-in viewer. `on_fail(message)` is called if
    the tool fails to start (git reports that within a moment; later failures go unnoticed)."""
    from .difftool import exit_ok, find_tool, launch
    tool = find_tool(repo)
    if tool is None:
        return False
    try:
        proc = launch(repo, tool, args)
    except OSError as e:
        on_fail(str(e))
        return True

    def check() -> None:
        if proc.poll() is not None and not exit_ok(args, proc.returncode):
            err = proc.stderr.read().decode(errors="replace").strip()
            on_fail(err or f"git difftool --tool={tool} exited with code {proc.returncode}")
    timer = QTimer(parent)   # owned by the window: no callback after it is closed
    timer.setSingleShot(True)
    timer.timeout.connect(check)
    timer.timeout.connect(timer.deleteLater)
    timer.start(1500)
    return True
