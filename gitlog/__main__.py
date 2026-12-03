"""Entry point:  gitlog commit [PATH ...]"""

from __future__ import annotations

import argparse
import os
import sys

from PyQt6.QtWidgets import QApplication, QMessageBox

from . import __version__
from .git import GitError, Repo


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gitlog", description="TortoiseGit-style git dialogs.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_commit = sub.add_parser("commit", help="open the commit dialog")
    p_commit.add_argument("paths", nargs="*", help="files or folders (default: current folder)")
    p_log = sub.add_parser("log", help="open the history window")
    p_log.add_argument("paths", nargs="*", help="files or folders (default: current folder)")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv[:1])
    app.setApplicationName("gitlog")
    app.setDesktopFileName("gitlog")

    paths = args.paths or [os.getcwd()]
    try:
        repo = Repo.discover(paths[0])
        pathspecs = [repo.relpath(p) for p in paths]
    except GitError as e:
        QMessageBox.critical(None, "gitlog", str(e))
        return 1

    if args.command == "commit":
        from .commit_dialog import CommitDialog
        dlg = CommitDialog(repo, pathspecs)
        dlg.show()
        return app.exec()
    if args.command == "log":
        from .log_window import LogWindow
        win = LogWindow(repo, pathspecs)
        win.show()
        return app.exec()
    return 2


if __name__ == "__main__":
    sys.exit(main())
