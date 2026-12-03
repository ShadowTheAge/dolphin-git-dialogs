"""A simple read-only unified diff viewer with coloured lines."""

from __future__ import annotations

from PyQt6.QtCore import Qt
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


class DiffDialog(QDialog):
    def __init__(self, title: str, diff: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Diff - {title}")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(1000, 700)

        view = QPlainTextEdit(self)
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        view.setPlainText(diff or "(no textual changes)")
        self._hl = DiffHighlighter(view.document())

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        buttons.rejected.connect(self.close)

        lay = QVBoxLayout(self)
        lay.addWidget(view)
        lay.addWidget(buttons)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.close)
