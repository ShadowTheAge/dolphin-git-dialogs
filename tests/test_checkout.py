import subprocess

from gitlog.git import CheckoutTarget, GitError
from tests.test_git import RepoFixture, sh


class CheckoutTest(RepoFixture):
    def setUp(self):
        super().setUp()
        self.write("a.txt", "1\n")
        self.commit_all("one")
        self.c1 = self.repo.git("rev-parse", "HEAD").strip()
        sh(self.dir, "tag", "v1")
        sh(self.dir, "branch", "old")
        self.write("a.txt", "2\n")
        self.commit_all("two")
        self.c2 = self.repo.git("rev-parse", "HEAD").strip()

    def head(self):
        return self.repo.git("rev-parse", "HEAD").strip()

    def test_branch_detached_tag(self):
        self.repo.checkout(CheckoutTarget("branch", "old"))
        self.assertEqual((self.repo.current_branch(), self.head()), ("old", self.c1))
        self.repo.checkout(CheckoutTarget("detached", self.c2))
        self.assertTrue(self.repo.current_branch().startswith("detached"))
        self.repo.checkout(CheckoutTarget("tag", "v1"))
        self.assertEqual(self.head(), self.c1)

    def test_new_branch_at_commit(self):
        self.repo.checkout(CheckoutTarget("new", self.c1, "feature/x"))
        self.assertEqual((self.repo.current_branch(), self.head()), ("feature/x", self.c1))
        with self.assertRaises(GitError):
            self.repo.checkout(CheckoutTarget("new", self.c1, "feature/x"))

    def test_new_branch_force_recreates_existing(self):
        self.repo.checkout(CheckoutTarget("new", self.c1, "old", True))
        self.assertEqual((self.repo.current_branch(), self.head()), ("old", self.c1))
        self.repo.checkout(CheckoutTarget("new", self.c2, "old", True))  # while it is the current branch
        self.assertEqual(self.head(), self.c2)

    def test_remote_tracking_branch(self):
        remote = self.dir / "remote.git"
        sh(self.dir, "init", "-q", "--bare", str(remote))
        sh(self.dir, "remote", "add", "origin", str(remote))
        sh(self.dir, "push", "-q", "origin", "old:feat")
        sh(self.dir, "fetch", "-q", "origin")
        self.repo.checkout(CheckoutTarget("remote", "origin/feat", "feat"))
        self.assertEqual(self.repo.current_branch(), "feat")
        self.assertEqual(self.repo.git("rev-parse", "--abbrev-ref", "feat@{upstream}").strip(), "origin/feat")

    def test_local_changes_keep_conflict_stash_discard(self):
        self.write("a.txt", "dirty\n")
        self.assertEqual(self.repo.local_change_count(), 1)
        with self.assertRaises(GitError):  # a.txt differs on 'old': git refuses to carry it
            self.repo.checkout(CheckoutTarget("branch", "old"), "keep")
        self.repo.checkout(CheckoutTarget("branch", "old"), "stash")
        self.assertEqual(self.repo.current_branch(), "old")
        self.assertIn("gitlog: before checkout", self.repo.git("stash", "list"))
        self.write("a.txt", "dirty again\n")
        self.repo.checkout(CheckoutTarget("branch", "main"), "discard")
        self.assertEqual((self.dir / "a.txt").read_text(), "2\n")

    def test_keep_carries_non_conflicting_changes(self):
        self.write("b.txt", "b\n")
        self.commit_all("three")
        self.write("b.txt", "local edit\n")
        self.repo.checkout(CheckoutTarget("new", "HEAD", "side"), "keep")
        self.assertEqual((self.dir / "b.txt").read_text(), "local edit\n")

    def test_reset_modes(self):
        self.write("a.txt", "dirty\n")
        self.repo.reset(self.c1, "soft")
        self.assertEqual(self.head(), self.c1)
        self.assertIn("a.txt", self.repo.git("diff", "--cached", "--name-only"))
        self.repo.reset(self.c2, "mixed")
        self.assertEqual(self.repo.git("diff", "--cached", "--name-only").strip(), "")
        self.assertEqual((self.dir / "a.txt").read_text(), "dirty\n")
        self.repo.reset(self.c1, "hard")
        self.assertEqual((self.dir / "a.txt").read_text(), "1\n")
        self.assertEqual(self.repo.count_commits(f"{self.c1}..{self.c2}"), 1)
        self.assertTrue(self.repo.is_ancestor(self.c1, self.c2))
