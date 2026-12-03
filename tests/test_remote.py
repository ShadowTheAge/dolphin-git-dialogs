import tempfile
import unittest
from pathlib import Path

from gitlog.git import GitError, Repo, run
from gitlog.remote_ops import fetch_args, pull_args, push_args
from scripts.make_test_repos import build


class ArgsTest(unittest.TestCase):
    def test_args(self):
        self.assertEqual(fetch_args(None), ["fetch", "--progress", "--prune", "--all"])
        self.assertEqual(fetch_args("origin", prune=False, tags=True), ["fetch", "--progress", "--tags", "origin"])
        self.assertEqual(pull_args("origin", "main", "rebase"),
                         ["pull", "--progress", "--rebase", "--autostash", "origin", "main"])
        self.assertEqual(push_args("origin", "dev", "dev", set_upstream=True),
                         ["push", "--progress", "--set-upstream", "origin", "refs/heads/dev:refs/heads/dev"])
        self.assertEqual(push_args("origin", "HEAD", "x", set_upstream=True, force=True),
                         ["push", "--progress", "--force-with-lease", "origin", "HEAD:refs/heads/x"])


class RemoteOpsTest(unittest.TestCase):
    """Runs the real commands against the generated test repos."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name) / "repos"

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        build(self.root)   # fresh repos for every test
        self.work = Repo(self.root / "work")

    def git(self, repo: Repo, args, ok=True):
        p = run(args, repo.root, check=False)
        if ok:
            self.assertEqual(p.returncode, 0, p.stderr.decode())
        return p

    def test_generated_state(self):
        w = self.work
        self.assertEqual(w.remotes(), ["backup", "origin"])
        self.assertEqual(w.upstream("main"), ("origin", "main"))
        self.assertIsNone(w.upstream("local-only"))
        self.assertEqual(w.ahead_behind("main", "refs/remotes/origin/main"), (1, 2))
        self.assertEqual(w.ahead_behind("feature/login", "refs/remotes/origin/feature/login"), (2, 0))
        self.assertIn("feature/search", w.remote_branches("origin"))
        self.assertEqual(w.pull_default_mode(), "merge")

    def test_fetch_all_gets_backup_branch(self):
        self.assertNotIn("hotfix/crash", self.work.remote_branches("backup"))
        self.git(self.work, fetch_args(None))
        self.assertIn("hotfix/crash", self.work.remote_branches("backup"))

    def test_pull_rebase_with_autostash_keeps_local_changes(self):
        self.git(self.work, pull_args("origin", "main", "rebase"))
        self.assertEqual(self.work.ahead_behind("main", "refs/remotes/origin/main"), (1, 0))
        self.assertIn("hello, world!!", (self.work.root / "src/app.py").read_text())

    def test_pull_ff_only_refuses_diverged(self):
        p = self.git(self.work, pull_args("origin", "main", "ff-only"), ok=False)
        self.assertNotEqual(p.returncode, 0)

    def test_pull_conflict(self):
        con = Repo(self.root / "conflict")
        p = self.git(con, pull_args("origin", "main", "merge"), ok=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertTrue(con.merge_in_progress())

    def test_push_tracking_and_new_branch(self):
        self.git(self.work, push_args("origin", "feature/login", "feature/login"))
        self.git(self.work, ["fetch", "-q", "origin"])
        self.assertEqual(self.work.ahead_behind("feature/login", "refs/remotes/origin/feature/login"), (0, 0))
        self.git(self.work, push_args("origin", "local-only", "local-only", set_upstream=True))
        self.assertEqual(self.work.upstream("local-only"), ("origin", "local-only"))

    def test_push_diverged_needs_force(self):
        p = self.git(self.work, push_args("origin", "main", "main"), ok=False)
        self.assertNotEqual(p.returncode, 0)
        # upstream got "Make it green" after work last fetched: the lease protects it
        p = self.git(self.work, push_args("origin", "main", "main", force=True), ok=False)
        self.assertIn("stale info", p.stderr.decode())
        self.git(self.work, fetch_args("origin"))
        self.git(self.work, push_args("origin", "main", "main", force=True))
        upstream = Repo(self.root / "upstream.git")
        self.assertEqual(upstream.git("rev-parse", "main").strip(), self.work.git("rev-parse", "main").strip())


if __name__ == "__main__":
    unittest.main()
