"""TortoiseGit-style log window: commit graph, search, per-commit file diff."""

from __future__ import annotations

import html

from PyQt6.QtCore import (
    QAbstractTableModel, QDateTime, QEvent, QModelIndex, QPointF, QRectF, QSettings, Qt, QThread, QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QBrush, QColor, QFont, QFontMetrics, QGuiApplication, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QPushButton, QSizePolicy, QSplitter, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem, QTableView, QTextBrowser, QToolBar, QTreeWidget, QTreeWidgetItem,
    QWidget,
)

from .checkout_dialog import CheckoutDialog, ResetDialog
from .diff_view import DiffView, open_in_difftool
from .difftool import commit_args, find_tool, tool_label
from .git import GitError, Repo
from .history import Commit, LogQuery, commit_diff, commit_files, diff_stats, stream_files, stream_log
from .jobs import Jobs
from .style import ADDED, MUTED, REMOVED, STATUS_COLORS, STATUS_NAMES

COL_GRAPH, COL_SUBJECT, COL_AUTHOR, COL_DATE, COL_SHA = range(5)
LANE_W = 14
LANE_COLORS = ["#3b82f6", "#16a34a", "#dc2626", "#9333ea", "#ea580c", "#0891b2", "#ca8a04",
               "#db2777", "#4f46e5", "#65a30d"]
LIMITS = [("Last 1,000", 1000), ("Last 5,000", 5000), ("Last 20,000", 20000),
          ("Last 100,000", 100000), ("All", None)]
SEARCH_MODES = ["All fields", "Message", "Author", "SHA", "Refs", "Files"]
REF_COLORS = {"head": "#16a34a", "remote": "#3b82f6", "tag": "#ca8a04", "HEAD": "#dc2626",
              "other": "#808080"}


# ---------------------------------------------------------------- workers --
class LogWorker(QThread):
    batch = pyqtSignal(int, object)
    done = pyqtSignal(int, str)

    def __init__(self, gen: int, repo: Repo, query: LogQuery, files: bool = False):
        super().__init__()
        self.gen, self.repo, self.query, self.files = gen, repo, query, files
        self.procs: list = []
        self.stopped = False

    def run(self) -> None:
        err = ""
        try:
            if self.files:
                acc: dict[str, str] = {}
                for sha, paths in stream_files(self.repo, self.query, self.procs):
                    acc[sha] = paths.lower()
                    if len(acc) >= 2000:
                        self.batch.emit(self.gen, acc)
                        acc = {}
                if acc:
                    self.batch.emit(self.gen, acc)
            else:
                for commits in stream_log(self.repo, self.query, self.procs):
                    if self.stopped:
                        break
                    self.batch.emit(self.gen, commits)
        except Exception as e:  # report instead of crashing the thread
            err = str(e)
        self.done.emit(self.gen, err)

    def stop(self) -> None:
        self.stopped = True
        for p in self.procs:
            if p.poll() is None:
                p.kill()


# ------------------------------------------------------------------ model --
class CommitModel(QAbstractTableModel):
    HEADERS = ["Graph", "Message", "Author", "Date", "SHA"]

    def __init__(self):
        super().__init__()
        self.commits: list[Commit] = []
        self.rows: list[int] = []        # indices into commits that are visible
        self.files: dict[str, str] = {}  # sha -> lowercased changed paths (for "Files" search)
        self.mode = SEARCH_MODES[0]
        self.text = ""
        self.max_lanes = 1

    # -- Qt API
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        c = self.commit(index.row())
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_SUBJECT:
                return c.subject
            if col == COL_AUTHOR:
                return c.author
            if col == COL_DATE:
                return QDateTime.fromSecsSinceEpoch(c.time).toString("yyyy-MM-dd HH:mm")
            if col == COL_SHA:
                return c.sha[:8]
        elif role == Qt.ItemDataRole.ToolTipRole:
            if col == COL_AUTHOR:
                return f"{c.author} <{c.email}>"
            if col == COL_SHA:
                return c.sha
            if col == COL_SUBJECT:
                return (c.subject + ("\n\n" + c.body if c.body else ""))[:2000]
        elif role == Qt.ItemDataRole.FontRole and col == COL_SHA:
            return QFont("monospace")
        return None

    # -- helpers
    def commit(self, row: int) -> Commit:
        return self.commits[self.rows[row]]

    def row_of(self, sha: str) -> int:
        for r, i in enumerate(self.rows):
            if self.commits[i].sha == sha:
                return r
        return -1

    @property
    def filtering(self) -> bool:
        return bool(self.text)

    def clear(self) -> None:
        self.beginResetModel()
        self.commits, self.rows, self.files, self.max_lanes = [], [], {}, 1
        self.endResetModel()

    def append(self, batch: list[Commit]) -> None:
        start = len(self.commits)
        self.commits.extend(batch)
        for c in batch:
            if c.graph and c.graph.width > self.max_lanes:
                self.max_lanes = c.graph.width
        new_rows = [start + k for k, c in enumerate(batch) if self._match(c)]
        if new_rows:
            self.beginInsertRows(QModelIndex(), len(self.rows), len(self.rows) + len(new_rows) - 1)
            self.rows.extend(new_rows)
            self.endInsertRows()

    def set_filter(self, mode: str, text: str) -> None:
        self.mode, self.text = mode, text.strip().lower()
        self.refilter()

    def refilter(self) -> None:
        self.beginResetModel()
        self.rows = [i for i, c in enumerate(self.commits) if self._match(c)]
        self.endResetModel()

    def _match(self, c: Commit) -> bool:
        t = self.text
        if not t:
            return True
        m = self.mode
        if m in ("Message", "All fields") and (t in c.subject.lower() or t in c.body.lower()):
            return True
        if m in ("Author", "All fields") and (t in c.author.lower() or t in c.email.lower()):
            return True
        if m in ("SHA", "All fields") and c.sha.startswith(t):
            return True
        if m in ("Refs", "All fields") and any(t in r.name.lower() for r in c.refs):
            return True
        if m == "Files" and t in self.files.get(c.sha, ""):
            return True
        return False


# -------------------------------------------------------------- delegates --
def _paint_background(painter, option, index):
    opt = QStyleOptionViewItem(option)
    opt.text = ""
    style = opt.widget.style() if opt.widget else QApplication.style()
    style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)


class GraphDelegate(QStyledItemDelegate):
    def paint(self, painter: QPainter, option, index) -> None:
        _paint_background(painter, option, index)
        model: CommitModel = index.model()
        c = model.commit(index.row())
        g = c.graph
        if g is None:
            return
        r = option.rect
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(r)
        x = lambda lane: r.left() + 4 + lane * LANE_W + LANE_W / 2
        top, mid, bot = r.top(), r.center().y() + 0.5, r.bottom() + 1

        def seg(a, b, y0, y1, color):
            pen = QPen(QColor(LANE_COLORS[color % len(LANE_COLORS)]), 1.6)
            painter.setPen(pen)
            path = QPainterPath(QPointF(x(a), y0))
            if a == b:
                path.lineTo(x(b), y1)
            else:
                ym = (y0 + y1) / 2
                path.cubicTo(QPointF(x(a), ym), QPointF(x(b), ym), QPointF(x(b), y1))
            painter.drawPath(path)

        for a, b in g.up:
            seg(a, b, top, mid, a)
        for a, b in g.down:
            seg(a, b, mid, bot, b if a == g.col else a)

        color = QColor(LANE_COLORS[g.col % len(LANE_COLORS)])
        is_head = any(ref.current or ref.kind == "HEAD" for ref in c.refs)
        rad = 4.5 if is_head else 3.5
        painter.setPen(QPen(color.darker(130), 1.2))
        painter.setBrush(QBrush(option.palette.base().color() if len(c.parents) > 1 else color))
        painter.drawEllipse(QPointF(x(g.col), mid), rad, rad)
        painter.restore()


def badge_layout(rect, font: QFont, refs) -> list[tuple[QRectF, object, QFont]]:
    """Where each ref badge goes inside a subject cell (shared by painting and clicking)."""
    r = rect.adjusted(4, 0, -4, 0)
    x = r.left()
    out = []
    for ref in refs:
        f = QFont(font)
        f.setBold(ref.current)
        w = QFontMetrics(f).horizontalAdvance(ref.name) + 10
        if x + w > r.right() - 40:
            break
        out.append((QRectF(x, r.top() + 2, w, r.height() - 4), ref, f))
        x += w + 4
    return out


class SubjectDelegate(QStyledItemDelegate):
    refClicked = pyqtSignal(int, object)   # row, Ref

    def paint(self, painter: QPainter, option, index) -> None:
        _paint_background(painter, option, index)
        c = index.model().commit(index.row())
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        text_color = option.palette.highlightedText().color() if selected else option.palette.text().color()
        r = option.rect.adjusted(4, 0, -4, 0)
        x = r.left()
        for box, ref, font in badge_layout(option.rect, option.font, c.refs):
            painter.setFont(font)
            col = QColor(REF_COLORS[ref.kind])
            fill = QColor(col)
            fill.setAlpha(55)
            painter.setPen(QPen(col, 1))
            painter.setBrush(fill)
            painter.drawRoundedRect(box, 3, 3)
            painter.setPen(text_color)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, ref.name)
            x = int(box.right()) + 4
        painter.setFont(option.font)
        painter.setPen(text_color)
        rest = r.adjusted(x - r.left(), 0, 0, 0)
        painter.drawText(rest, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                         option.fontMetrics.elidedText(c.subject, Qt.TextElideMode.ElideRight, rest.width()))
        painter.restore()

    def ref_at(self, option, index, pos) -> object | None:
        c = index.model().commit(index.row())
        for box, ref, _f in badge_layout(option.rect, option.font, c.refs):
            if box.contains(QPointF(pos)) and ref.kind != "HEAD":
                return ref
        return None

    def editorEvent(self, event, model, option, index) -> bool:
        t = event.type()
        if t == QEvent.Type.MouseMove:
            view = self.parent()
            on_ref = self.ref_at(option, index, event.position()) is not None
            view.viewport().setCursor(Qt.CursorShape.PointingHandCursor if on_ref else Qt.CursorShape.ArrowCursor)
        elif t == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            ref = self.ref_at(option, index, event.position())
            if ref is not None:
                self.refClicked.emit(index.row(), ref)
                return True
        return super().editorEvent(event, model, option, index)


# ----------------------------------------------------------------- window --
class LogWindow(QMainWindow):
    def __init__(self, repo: Repo, pathspecs: list[str]):
        super().__init__()
        self.repo = repo
        self.scope = [p for p in pathspecs if p != "."]
        self.settings = QSettings("gitlog", "gitlog")
        self.gen = 0
        self.workers: list[LogWorker] = []
        self.loading = False
        self.files_state = "none"   # none | loading | ready
        self.pending_select: str | None = None
        self.current_sha: str | None = None
        self.current_files = []
        self._stats_pending: str | None = None
        self.jobs = Jobs(self)

        scope_txt = repo.root.name + ("" if not self.scope else " / " + ", ".join(self.scope))
        self.setWindowTitle(f"Log - {scope_txt}")
        self._build_ui()
        self._restore()
        self.reload()

    # ---- UI ----------------------------------------------------------------
    def _build_ui(self) -> None:
        self._remote_buttons: list[QPushButton] = []
        tb = QToolBar()
        tb.setMovable(False)
        self.addToolBar(tb)
        self.whole_cb = QCheckBox("Whole project")
        self.whole_cb.setToolTip("Unchecked: only history of the selected file(s)/folder(s)")
        if not self.scope:
            self.whole_cb.setChecked(True)
            self.whole_cb.setEnabled(False)
        self.all_cb = QCheckBox("All branches")
        self.all_cb.setToolTip("Unchecked: only the current branch (HEAD and its ancestors)")
        for w in (self.whole_cb, self.all_cb):
            w.toggled.connect(lambda _: self.reload())
            tb.addWidget(w)
        tb.addSeparator()
        tb.addWidget(QLabel(" Search: "))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(SEARCH_MODES)
        self.mode_combo.currentTextChanged.connect(self._mode_changed)
        tb.addWidget(self.mode_combo)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("Filter commits  (Ctrl+F)")
        self.search.setMinimumWidth(260)
        self.search.textChanged.connect(lambda _: self.search_timer.start())
        tb.addWidget(self.search)
        self.search_timer = QTimer(self, singleShot=True, interval=200, timeout=self._apply_filter)
        tb.addSeparator()
        tb.addWidget(QLabel(" Show: "))
        self.limit_combo = QComboBox()
        for label, _n in LIMITS:
            self.limit_combo.addItem(label)
        self.limit_combo.setToolTip("How many recent commits to load. Search only looks at loaded commits.")
        self.limit_combo.currentIndexChanged.connect(lambda _: self.reload())
        tb.addWidget(self.limit_combo)
        for kind in ("fetch", "pull", "push"):
            btn = QPushButton(kind.title() + "…")
            btn.clicked.connect(lambda _=False, k=kind: self.remote_op(k))
            self._remote_buttons.append(btn)
        refresh = QPushButton("Refresh")
        refresh.setToolTip("F5")
        refresh.clicked.connect(self.reload)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(spacer)
        self.resolve_btn = QPushButton("Resolve conflicts…")
        self.resolve_btn.setStyleSheet(f"color: {REMOVED}; font-weight: bold;")
        self.resolve_btn.clicked.connect(self.open_resolve)
        self.resolve_action = tb.addWidget(self.resolve_btn)
        self.resolve_action.setVisible(False)
        for btn in self._remote_buttons:
            tb.addWidget(btn)
        tb.addSeparator()
        tb.addWidget(refresh)

        # commit table
        self.model = CommitModel()
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        vh = self.table.verticalHeader()
        vh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vh.setDefaultSectionSize(self.fontMetrics().height() + 6)
        self.table.setItemDelegateForColumn(COL_GRAPH, GraphDelegate(self.table))
        self.subject_delegate = SubjectDelegate(self.table)
        self.subject_delegate.refClicked.connect(
            lambda row, ref: self.open_checkout(self.model.commit(row), ref))
        self.table.setItemDelegateForColumn(COL_SUBJECT, self.subject_delegate)
        self.table.setMouseTracking(True)   # hand cursor over clickable ref badges
        hh = self.table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setSectionResizeMode(COL_SUBJECT, QHeaderView.ResizeMode.Stretch)
        for col, w in ((COL_AUTHOR, 150), (COL_DATE, 130), (COL_SHA, 80)):
            hh.resizeSection(col, w)
        self.table.selectionModel().currentRowChanged.connect(lambda *_: self.select_timer.start())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._commit_menu)
        self.select_timer = QTimer(self, singleShot=True, interval=120, timeout=self._load_selected)

        # details
        self.info = QTextBrowser()
        self.info.setOpenLinks(False)
        self.info.anchorClicked.connect(lambda url: self.select_sha(url.toString().removeprefix("commit:")))
        self.files = QTreeWidget()
        self.files.setHeaderLabels(["File", "Status", "Added", "Removed"])
        self.files.setRootIsDecorated(False)
        self.files.setUniformRowHeights(True)
        fh = self.files.header()
        fh.setStretchLastSection(False)
        fh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3):
            fh.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.files.currentItemChanged.connect(lambda *_: self._show_file_diff())
        self.files.itemDoubleClicked.connect(lambda it, _c: self._external_diff(it))
        self.files.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.files.customContextMenuRequested.connect(self._files_menu)
        self.diff = DiffView()

        left = QSplitter(Qt.Orientation.Vertical)
        left.addWidget(self.info)
        left.addWidget(self.files)
        left.setStretchFactor(1, 2)
        self.bottom = QSplitter(Qt.Orientation.Horizontal)
        self.bottom.addWidget(left)
        self.bottom.addWidget(self.diff)
        self.bottom.setStretchFactor(1, 2)
        self.left = left
        self.main_split = QSplitter(Qt.Orientation.Vertical)
        self.main_split.addWidget(self.table)
        self.main_split.addWidget(self.bottom)
        self.main_split.setStretchFactor(0, 3)
        self.main_split.setStretchFactor(1, 2)
        self.setCentralWidget(self.main_split)

        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.RichText)
        self.status.linkActivated.connect(self._status_link)
        self.statusBar().addWidget(self.status, 1)
        self.tracking = QLabel()
        self.statusBar().addPermanentWidget(self.tracking)

        QShortcut(QKeySequence.StandardKey.Find, self, lambda: (self.search.setFocus(), self.search.selectAll()))
        QShortcut(QKeySequence(Qt.Key.Key_F5), self, self.reload)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self._escape)
        QShortcut(QKeySequence.StandardKey.Copy, self.table, self._copy_sha,
                  context=Qt.ShortcutContext.WidgetShortcut)

    # ---- loading -----------------------------------------------------------
    def query(self) -> LogQuery:
        return LogQuery(
            pathspecs=[] if self.whole_cb.isChecked() else self.scope,
            all_branches=self.all_cb.isChecked(),
            limit=LIMITS[self.limit_combo.currentIndex()][1],
        )

    def reload(self) -> None:
        if self.current_sha and not self.pending_select:
            self.pending_select = self.current_sha
        for w in self.workers:
            w.stop()
        self.gen += 1
        self.model.clear()
        self.files_state = "none"
        self.loading = True
        self._update_graph_column()
        self._start_worker(LogWorker(self.gen, self.repo, self.query()), self._on_batch, self._on_done)
        if self.mode_combo.currentText() == "Files" and self.search.text().strip():
            self._load_files()
        self._update_status()
        self.jobs.start("tracking", self._tracking_info, self._show_tracking)
        self.jobs.start("conflicts", self._conflict_info, self._show_conflicts)

    def _conflict_info(self) -> tuple[int, str | None]:
        from .merge import conflicts, operation
        return len(conflicts(self.repo)), operation(self.repo).kind

    def _show_conflicts(self, result) -> None:
        n, op = (0, None) if isinstance(result, Exception) else result
        self.resolve_action.setVisible(bool(n or op))
        if n:
            self.resolve_btn.setText(f"Resolve conflicts ({n})…")
        elif op:
            self.resolve_btn.setText(f"Finish {op}…")

    def _tracking_info(self) -> str:
        branch = self.repo.git("branch", "--show-current").strip()
        if not branch:
            return "detached HEAD"
        up = self.repo.upstream(branch)
        if not up:
            return f"{branch} (no upstream)"
        ab = self.repo.ahead_behind(branch, f"refs/remotes/{up[0]}/{up[1]}")
        if ab is None:
            return f"{branch} → {up[0]}/{up[1]} (gone)"
        ahead, behind = ab
        state = "up to date" if not ahead and not behind else f"↑{ahead} ↓{behind}"
        return f"{branch} → {up[0]}/{up[1]}  {state}"

    def _show_tracking(self, result) -> None:
        self.tracking.setText("" if isinstance(result, Exception) else result)
        self.tracking.setToolTip("Commits to push (↑) and to pull (↓), as of the last fetch")

    def remote_op(self, kind: str) -> None:
        from .remote_dialogs import run_remote_op
        if run_remote_op(kind, self.repo, self):
            self.reload()

    def _start_worker(self, w: LogWorker, on_batch, on_done) -> None:
        w.batch.connect(on_batch)
        w.done.connect(on_done)
        w.finished.connect(lambda: self.workers.remove(w) if w in self.workers else None)
        self.workers.append(w)
        w.start()

    def _on_batch(self, gen: int, commits: list[Commit]) -> None:
        if gen != self.gen:
            return
        first = not self.model.commits
        self.model.append(commits)
        self._update_graph_column()
        if self.pending_select and any(c.sha == self.pending_select for c in commits):
            self.select_sha(self.pending_select)
            self.pending_select = None
        elif first and self.pending_select is None and self.model.rowCount():
            self.table.selectRow(0)
        self._update_status()

    def _on_done(self, gen: int, err: str) -> None:
        if gen != self.gen:
            return
        self.loading = False
        if self.pending_select:  # previously selected commit is not in the new list
            self.pending_select = None
            if self.model.rowCount() and not self.table.selectionModel().hasSelection():
                self.table.selectRow(0)
        if err:
            QMessageBox.warning(self, "Log", err)
        self._update_status()

    def _load_files(self) -> None:
        if self.files_state != "none":
            return
        self.files_state = "loading"
        self._start_worker(LogWorker(self.gen, self.repo, self.query(), files=True),
                           self._on_files, self._on_files_done)
        self._update_status()

    def _on_files(self, gen: int, files: dict) -> None:
        if gen == self.gen:
            self.model.files.update(files)

    def _on_files_done(self, gen: int, err: str) -> None:
        if gen != self.gen:
            return
        self.files_state = "ready"
        if self.mode_combo.currentText() == "Files":
            self._apply_filter()
        self._update_status()

    # ---- filtering ---------------------------------------------------------
    def _mode_changed(self, mode: str) -> None:
        if mode == "Files" and self.search.text().strip():
            self._load_files()
        self._apply_filter()

    def _apply_filter(self) -> None:
        mode, text = self.mode_combo.currentText(), self.search.text()
        if mode == "Files" and text.strip():
            self._load_files()
        keep = self.current_sha
        self.model.set_filter(mode, text)
        self._update_graph_column()
        if keep and self.model.row_of(keep) >= 0:
            self.select_sha(keep)
        elif self.model.rowCount():
            self.table.selectRow(0)
        self._update_status()

    def _update_graph_column(self) -> None:
        # the graph only makes sense for an unfiltered, connected history
        hide = self.model.filtering
        self.table.setColumnHidden(COL_GRAPH, hide)
        if not hide:
            lanes = min(self.model.max_lanes, 24)
            self.table.horizontalHeader().resizeSection(COL_GRAPH, lanes * LANE_W + 10)

    def _update_status(self) -> None:
        total = len(self.model.commits)
        limit = self.query().limit
        parts = []
        if self.loading:
            parts.append(f"Loading… {total:,} commits")
        elif self.model.filtering:
            parts.append(f"{self.model.rowCount():,} of {total:,} commits match")
        else:
            parts.append(f"{total:,} commits")
        if self.files_state == "loading":
            parts.append("indexing changed files…")
        if not self.loading and limit and total >= limit:
            what = "Searched" if self.model.filtering else "Showing"
            parts.append(f"{what} only the last {limit:,} — <a href='all'>load all history</a>")
        self.status.setText("  ·  ".join(parts))

    def _status_link(self, link: str) -> None:
        if link == "all":
            self.limit_combo.setCurrentIndex(len(LIMITS) - 1)

    # ---- selection / details ----------------------------------------------
    def select_sha(self, sha: str) -> None:
        row = self.model.row_of(sha)
        if row >= 0:
            self.table.selectRow(row)
            self.table.scrollTo(self.model.index(row, 0), QAbstractItemView.ScrollHint.PositionAtCenter)

    def _selected_commit(self) -> Commit | None:
        idx = self.table.currentIndex()
        return self.model.commit(idx.row()) if idx.isValid() and idx.row() < self.model.rowCount() else None

    def _load_selected(self) -> None:
        c = self._selected_commit()
        if c is None or c.sha == self.current_sha:
            return
        self.current_sha = c.sha
        self.current_files = []
        self.info.setHtml(self._details_html(c))
        self.files.clear()
        self.files.addTopLevelItem(QTreeWidgetItem(["Loading…"]))
        self.diff.setPlainText("Loading…")
        sha = c.sha
        # One git process at a time (parallel ones make a hard disk seek back and forth):
        # file list without line counts (trees only, fast) -> diff -> line counts (now cached).
        self._stats_pending = sha
        self.jobs.start("files", lambda: commit_files(self.repo, sha, stats=False),
                        lambda r: self._files_loaded(sha, r, then_diff=True))

    def _files_loaded(self, sha: str, result, then_diff: bool = False, keep_current: bool = False) -> None:
        if sha != self.current_sha:
            return
        selected_paths = None
        if keep_current and self.files.currentItem():
            selected_paths = self.files.currentItem().data(0, Qt.ItemDataRole.UserRole)
        self.files.blockSignals(True)
        self.files.clear()
        if isinstance(result, Exception):
            self.files.addTopLevelItem(QTreeWidgetItem([str(result)]))
            self.files.blockSignals(False)
            return
        self.current_files = result
        scope = [] if self.whole_cb.isChecked() else self.scope
        in_scope = lambda p: not scope or any(p == s or p.startswith(s.rstrip("/") + "/") for s in scope)
        have_stats = any(f.added is not None or f.removed is not None for f in result) or not then_diff
        fmt = lambda n: ("bin" if n is None else str(n)) if have_stats else "…"
        add = sum(f.added or 0 for f in result)
        rem = sum(f.removed or 0 for f in result)
        all_item = QTreeWidgetItem([f"All files ({len(result)})", "",
                                    f"+{add}" if have_stats else "…", f"−{rem}" if have_stats else "…"])
        font = all_item.font(0)
        font.setItalic(True)
        all_item.setFont(0, font)
        self.files.addTopLevelItem(all_item)
        grey = QColor(MUTED)
        for f in result:
            label = f.path if not f.orig_path else f"{f.path}  ←  {f.orig_path}"
            status = STATUS_NAMES.get(f.status, f.status)
            it = QTreeWidgetItem([label, status,
                                  ("+" if f.added is not None else "") + fmt(f.added),
                                  ("−" if f.removed is not None else "") + fmt(f.removed)])
            it.setData(0, Qt.ItemDataRole.UserRole, [f.path] + ([f.orig_path] if f.orig_path else []))
            color = QColor(STATUS_COLORS.get(status, MUTED))
            if not in_scope(f.path):   # outside the selected file/folder: dimmed
                color.setAlpha(110)
            it.setForeground(0, color)
            it.setForeground(1, color)
            it.setForeground(2, QColor(ADDED) if f.added else grey)
            it.setForeground(3, QColor(REMOVED) if f.removed else grey)
            for col in (2, 3):
                it.setTextAlignment(col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.files.addTopLevelItem(it)
        for col in (2, 3):
            all_item.setTextAlignment(col, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        current = all_item
        if selected_paths:
            for i in range(1, self.files.topLevelItemCount()):
                if self.files.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole) == selected_paths:
                    current = self.files.topLevelItem(i)
        self.files.setCurrentItem(current)
        self.files.blockSignals(False)
        if then_diff:
            self._show_file_diff()

    def _load_stats(self, sha: str) -> None:
        if self._stats_pending != sha:
            return
        self._stats_pending = None
        self.jobs.start("stats", lambda: commit_files(self.repo, sha),
                        lambda r: self._files_loaded(sha, r, keep_current=True)
                        if not isinstance(r, Exception) else None)

    def _external_diff(self, item) -> None:
        """Double-click on a file (or "All files": a folder comparison) opens the external tool."""
        c = self._selected_commit()
        if c is None or c.sha != self.current_sha or item is None or not self.current_files:
            return
        paths = item.data(0, Qt.ItemDataRole.UserRole)
        args = commit_args(c.sha, c.parents, paths, dir_diff=paths is None)
        fail = lambda msg: QMessageBox.warning(self, "Diff tool", f"The external diff tool failed:\n\n{msg}")
        if not open_in_difftool(self, self.repo, args, fail):
            self.statusBar().showMessage("No external diff tool found: install Meld, KDiff3 or Kompare, "
                                         "or set git's diff.guitool.", 10000)

    def _files_menu(self, pos) -> None:
        item = self.files.itemAt(pos)
        if item is None or not self.current_files:
            return
        menu = QMenu(self)
        tool = find_tool(self.repo)
        paths = item.data(0, Qt.ItemDataRole.UserRole)
        if tool:
            menu.addAction(f"Diff in {tool_label(tool)}" if paths else f"Compare all files in {tool_label(tool)}",
                           lambda: self._external_diff(item))
        if paths:
            menu.addAction("Copy path", lambda: QGuiApplication.clipboard().setText(str(self.repo.root / paths[0])))
        if not menu.isEmpty():
            menu.exec(self.files.viewport().mapToGlobal(pos))

    def _show_file_diff(self) -> None:
        if not self.current_sha:
            return
        item = self.files.currentItem()
        paths = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        sha = self.current_sha
        self.jobs.start("diff", lambda: commit_diff(self.repo, sha, paths),
                        lambda r: self._diff_loaded(sha, paths, r))

    def _diff_loaded(self, sha: str, paths, result) -> None:
        if sha != self.current_sha:
            return
        if isinstance(result, Exception):
            self.diff.setPlainText(str(result))
            return
        text, truncated = result
        self.diff.set_diff(text)
        if self._stats_pending != sha:
            return
        if paths is None and not truncated and self.current_files:
            # complete all-files diff: count lines from it instead of running git again
            stats = diff_stats(text)
            if all(f.path in stats for f in self.current_files):
                self._stats_pending = None
                for f in self.current_files:
                    f.added, f.removed = stats[f.path]
                self._files_loaded(sha, self.current_files, keep_current=True)
                return
        self._load_stats(sha)

    def _details_html(self, c: Commit) -> str:
        e = html.escape
        when = lambda t: QDateTime.fromSecsSinceEpoch(t).toString("yyyy-MM-dd HH:mm:ss")
        parents = " ".join(f"<a href='commit:{p}'>{p[:8]}</a>" for p in c.parents) or "(root commit)"
        rows = [
            ("SHA", f"<code>{c.sha}</code>"),
            ("Author", f"{e(c.author)} &lt;{e(c.email)}&gt; · {when(c.time)}"),
        ]
        if (c.committer, c.cemail) != (c.author, c.email) or c.ctime != c.time:
            rows.append(("Committer", f"{e(c.committer)} &lt;{e(c.cemail)}&gt; · {when(c.ctime)}"))
        rows.append(("Parents", parents))
        if c.refs:
            rows.append(("Refs", ", ".join(e(r.name) for r in c.refs)))
        message = (c.subject + "\n\n" + c.body).strip()
        table = "".join(f"<tr><td style='color:gray;padding-right:8px'>{k}</td><td>{v}</td></tr>"
                        for k, v in rows)
        return (f"<table cellspacing=0>{table}</table>"
                f"<pre style='white-space:pre-wrap;font-family:sans-serif'>{e(message)}</pre>")

    # ---- misc --------------------------------------------------------------
    def _commit_menu(self, pos) -> None:
        c = self._selected_commit()
        if not c:
            return
        cb = QGuiApplication.clipboard()
        menu = QMenu(self)
        menu.addAction("Checkout…", lambda: self.open_checkout(c))
        for ref in c.refs:
            if ref.kind in ("head", "remote", "tag") and not ref.current:
                menu.addAction(f"Checkout {ref.name}…", lambda r=ref: self.open_checkout(c, r))
        menu.addAction("Reset current branch to here…", lambda: self.open_reset(c))
        menu.addSeparator()
        into = self.repo.git("branch", "--show-current").strip() or "HEAD"
        menu.addAction(f"Merge into {into}…", lambda: self.open_merge(c))
        for ref in c.refs:
            if ref.kind in ("head", "remote", "tag") and not ref.current:
                menu.addAction(f"Merge {ref.name} into {into}…", lambda r=ref: self.open_merge(c, r))
        menu.addSeparator()
        menu.addAction("Copy SHA", lambda: cb.setText(c.sha))
        menu.addAction("Copy short SHA", lambda: cb.setText(c.sha[:8]))
        menu.addAction("Copy subject", lambda: cb.setText(c.subject))
        menu.addAction("Copy message", lambda: cb.setText((c.subject + "\n\n" + c.body).strip()))
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def open_checkout(self, commit: Commit, ref=None) -> None:
        dlg = CheckoutDialog(self.repo, commit, ref, self)
        if dlg.exec():
            self._after_action(f"Checked out {dlg.target().label}.", dlg.output)

    def open_merge(self, commit: Commit, ref=None) -> None:
        from .merge_dialog import MergeDialog
        dlg = MergeDialog(self.repo, commit, ref, self)
        if not dlg.exec():
            return
        what = dlg.rev()[1]
        if dlg.status == "conflicts":
            self.reload()
            self.open_resolve()
        elif dlg.uncommitted:
            self.reload()
            if QMessageBox.question(self, "Merge", f"Merged {what} without committing: the changes are staged."
                                    "\n\nOpen the commit dialog now?") == QMessageBox.StandardButton.Yes:
                self.open_commit()
        else:
            self._after_action(f"Merged {what} into {dlg.into}.", dlg.output)

    def open_resolve(self) -> None:
        from .merge_dialog import open_resolve
        open_resolve(self.repo, self)
        self.reload()

    def open_commit(self) -> None:
        from .commit_dialog import CommitDialog
        self._commit_dlg = CommitDialog(self.repo, [self.repo.relpath(str(self.repo.root))])
        self._commit_dlg.finished.connect(lambda _r: self.reload())
        self._commit_dlg.show()

    def open_reset(self, commit: Commit) -> None:
        try:
            branch = self.repo.current_branch()
        except GitError as e:
            QMessageBox.critical(self, "Reset", str(e))
            return
        dlg = ResetDialog(self.repo, commit, branch, self)
        if dlg.exec():
            self._after_action(f"Reset {branch} to {commit.sha[:8]}.", dlg.output)

    def _after_action(self, summary: str, output: str) -> None:
        self.statusBar().showMessage(summary + ("  " + output.splitlines()[-1] if output else ""), 10000)
        self.reload()   # refs and HEAD moved

    def _copy_sha(self) -> None:
        c = self._selected_commit()
        if c:
            QGuiApplication.clipboard().setText(c.sha)

    def _escape(self) -> None:
        if self.search.text():
            self.search.clear()
        else:
            self.close()

    def _restore(self) -> None:
        s = self.settings
        geo = s.value("log/geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        else:
            self.resize(1200, 850)
        for key, split in (("log/main", self.main_split), ("log/bottom", self.bottom), ("log/left", self.left)):
            st = s.value(key)
            if st is not None:
                split.restoreState(st)
        for w in (self.all_cb, self.limit_combo, self.mode_combo):
            w.blockSignals(True)
        self.all_cb.setChecked(s.value("log/allBranches", False, type=bool))
        self.limit_combo.setCurrentIndex(s.value("log/limit", 1, type=int))
        mode = s.value("log/searchMode", SEARCH_MODES[0])
        if mode in SEARCH_MODES:
            self.mode_combo.setCurrentText(mode)
        for w in (self.all_cb, self.limit_combo, self.mode_combo):
            w.blockSignals(False)

    def closeEvent(self, event) -> None:
        s = self.settings
        s.setValue("log/geometry", self.saveGeometry())
        s.setValue("log/main", self.main_split.saveState())
        s.setValue("log/bottom", self.bottom.saveState())
        s.setValue("log/left", self.left.saveState())
        s.setValue("log/allBranches", self.all_cb.isChecked())
        s.setValue("log/limit", self.limit_combo.currentIndex())
        s.setValue("log/searchMode", self.mode_combo.currentText())
        for w in self.workers:
            w.stop()
        self.jobs.shutdown()   # kills every git process this window started
        for w in list(self.workers):
            w.wait(3000)
        super().closeEvent(event)
