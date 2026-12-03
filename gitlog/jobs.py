"""Run blocking git calls off the UI thread; only the newest result of a channel is used."""

from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from . import git


class Job(QThread):
    result = pyqtSignal(object)  # the return value, or the Exception raised

    def __init__(self, fn: Callable[[], object]):
        super().__init__()
        self.fn = fn

    def run(self) -> None:
        try:
            value = self.fn()
        except Exception as e:  # handed to the UI thread instead of crashing this one
            value = e
        self.result.emit(value)


class Jobs(QObject):
    """Owns background jobs. `start(channel, fn, done)` drops results of older jobs on the same channel."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running: set[Job] = set()
        self._latest: dict[str, int] = {}
        self._counter = 0

    def start(self, channel: str, fn: Callable[[], object], done: Callable[[object], None]) -> None:
        self._counter += 1
        token = self._latest[channel] = self._counter
        job = Job(fn)
        job.result.connect(lambda v: done(v) if self._latest.get(channel) == token else None)
        job.finished.connect(lambda: self._running.discard(job))
        self._running.add(job)
        job.start()

    def busy(self) -> bool:
        return bool(self._running)

    def shutdown(self) -> None:
        """Kill all git processes and wait for the threads (they end as soon as git is gone)."""
        self._latest.clear()
        git.kill_all()
        for job in list(self._running):
            job.wait(3000)
