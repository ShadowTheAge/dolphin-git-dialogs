import tempfile
import unittest
from pathlib import Path

from gitlog.git import GitError, Repo, run
from gitlog.merge import (abort, conflicts, finish, has_markers, launch_mergetool, mark_resolved,
                          merge, merge_args, operation, use_side)
from scripts.make_test_repos import build


class MergeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name) / "repos"

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        build(self.root)
        self.repo = Repo(self.root / "merge")

    def g(self, *a):
        return self.repo.git(*a).strip()

    def parents(self, rev="HEAD"):
        return self.g("rev-list", "--parents", "-n1", rev).split()[1:]

    def read(self, rel):
        return (self.repo.root / rel).read_text()

    def test_args(self):
        self.assertEqual(merge_args("x"), ["merge", "--no-edit", "--ff", "x"])
        self.assertEqual(merge_args("x", "no-ff", commit=False, message="m", autostash=True),
                         ["merge", "--no-edit", "--no-ff", "--no-commit", "--autostash", "-m", "m", "x"])
        self.assertEqual(merge_args("x", "no-ff", squash=True, message="m"), ["merge", "--no-edit", "--squash", "x"])

    def test_clean_no_ff_and_ff_only(self):
        self.assertEqual(merge(self.repo, merge_args("clean", "no-ff"))[0], "ok")
        self.assertEqual(len(self.parents()), 2)
        self.assertEqual(self.g("log", "-1", "--format=%s"), "Merge branch 'clean'")
        with self.assertRaises(GitError):          # needs a merge commit now
            merge(self.repo, merge_args("ff-ahead", "ff-only"))
        self.g("reset", "-q", "--hard", "HEAD^")
        self.assertEqual(merge(self.repo, merge_args("ff-ahead", "ff-only"))[0], "ok")
        self.assertEqual(self.g("rev-parse", "HEAD"), self.g("rev-parse", "ff-ahead"))

    def test_conflicts_resolve_and_commit(self):
        status, out = merge(self.repo, merge_args("conflicts"))
        self.assertEqual(status, "conflicts", out)
        kinds = {c.path: (c.kind, c.can_use_tool) for c in conflicts(self.repo)}
        self.assertEqual(kinds, {"app.py": ("both modified", True), "config.ini": ("both modified", True),
                                 "new.txt": ("both added", True), "old.txt": ("deleted by B", False)})
        op = operation(self.repo)
        self.assertEqual((op.kind, op.ours, op.theirs), ("merge", "main", "conflicts"))

        use_side(self.repo, ["old.txt"], "theirs")      # B deleted it
        self.assertFalse((self.repo.root / "old.txt").exists())
        use_side(self.repo, ["new.txt", "config.ini"], "ours")
        self.assertEqual(self.read("config.ini").splitlines()[1], "color = red")
        self.assertTrue(has_markers(self.repo, "app.py"))
        (self.repo.root / "app.py").write_text(self.read("app.py").replace("<<<<<<< HEAD\n", "")
                                               .split("=======")[0] + "    return 0\n")
        self.assertFalse(has_markers(self.repo, "app.py"))
        mark_resolved(self.repo, ["app.py"])
        self.assertEqual(conflicts(self.repo), [])

        finish(self.repo, op, "Merge conflicts\n\n# a comment line\nResolved by hand.\n")
        self.assertEqual(len(self.parents()), 2)
        self.assertEqual(self.g("log", "-1", "--format=%B"), "Merge conflicts\n\nResolved by hand.")
        self.assertEqual(operation(self.repo).kind, None)
        self.assertEqual(self.g("status", "--porcelain"), "")

    def test_abort_restores(self):
        head = self.g("rev-parse", "HEAD")
        merge(self.repo, merge_args("conflicts"))
        abort(self.repo, operation(self.repo))
        self.assertEqual(self.g("rev-parse", "HEAD"), head)
        self.assertEqual(self.g("status", "--porcelain"), "")
        with self.assertRaises(GitError):
            abort(self.repo, operation(self.repo))

    def test_squash_and_autostash(self):
        (self.repo.root / "config.ini").write_text("[app]\ncolor = red\nsize = 12\n")   # local change
        status, _ = merge(self.repo, merge_args("clean", squash=True, autostash=True))
        self.assertEqual(status, "ok")
        self.assertEqual(operation(self.repo).kind, None)              # no MERGE_HEAD for squash
        self.assertIn("feature.py", self.g("diff", "--cached", "--name-only"))
        self.assertIn("Squashed commit", self.repo.pending_message())
        # with --squash/--no-commit git keeps the stash until the commit, then re-applies it
        self.assertNotIn("size = 12", self.read("config.ini"))
        self.g("commit", "-q", "--only", "-m", "squashed", "--", "feature.py")
        self.assertIn("size = 12", self.read("config.ini"))

    def test_rebase_conflict_continue(self):
        self.g("switch", "-q", "conflicts")
        p = run(["rebase", "main"], self.repo.root, check=False)
        self.assertNotEqual(p.returncode, 0)
        op = operation(self.repo)
        self.assertEqual(op.kind, "rebase")
        self.assertIn("Make it green", op.theirs)
        use_side(self.repo, [c.path for c in conflicts(self.repo)], "theirs")
        finish(self.repo, op)                     # next commit conflicts too
        self.assertEqual(operation(self.repo).kind, "rebase")
        use_side(self.repo, [c.path for c in conflicts(self.repo)], "theirs")
        finish(self.repo, operation(self.repo))
        self.assertEqual(operation(self.repo).kind, None)
        self.assertEqual(self.g("branch", "--show-current"), "conflicts")
        self.assertTrue(self.repo.is_ancestor("main", "HEAD"))

    def test_mergetool(self):
        self.g("config", "mergetool.fake.cmd", 'cat "$REMOTE" > "$MERGED"')
        self.g("config", "mergetool.fake.trustExitCode", "true")
        merge(self.repo, merge_args("conflicts"))
        p = launch_mergetool(self.repo, "fake", "config.ini")
        self.assertEqual(p.wait(10), 0, p.stdout.read().decode())
        self.assertNotIn("config.ini", [c.path for c in conflicts(self.repo)])
        self.assertIn("color = green", self.read("config.ini"))
        self.assertFalse(list(self.repo.root.glob("config.ini.orig")))


if __name__ == "__main__":
    unittest.main()
