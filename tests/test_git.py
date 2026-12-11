import subprocess
import tempfile
import unittest
from pathlib import Path

from gitlog.git import GitError, Repo


def sh(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class RepoFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        sh(self.dir, "init", "-q", "-b", "main")
        sh(self.dir, "config", "user.name", "Test")
        sh(self.dir, "config", "user.email", "test@example.com")
        sh(self.dir, "config", "commit.gpgsign", "false")
        self.repo = Repo(self.dir)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit_all(self, msg="init"):
        sh(self.dir, "add", "-A")
        sh(self.dir, "commit", "-q", "-m", msg)

    def by_path(self, **kw):
        return {c.path: c for c in self.repo.changes(**kw)}


class RepoTest(RepoFixture):
    def test_unborn_repo_untracked_line_counts(self):
        self.write("a.txt", "1\n2\n3\n")
        self.write("sub/b.txt", "x")  # no trailing newline
        ch = self.by_path()
        self.assertEqual((ch["a.txt"].added, ch["a.txt"].status), (3, "Unversioned"))
        self.assertEqual(ch["sub/b.txt"].added, 1)

    def test_numstat_modified_deleted_renamed_staged_and_unstaged(self):
        self.write("a.txt", "1\n2\n3\n")
        self.write("del.txt", "x\ny\n")
        self.write("old name [1].txt", "a\nb\nc\nd\ne\n")
        self.commit_all()
        self.write("a.txt", "1\nTWO\n3\n4\n")          # +2 -1
        (self.dir / "del.txt").unlink()
        sh(self.dir, "mv", "old name [1].txt", "new name.txt")
        self.write("staged.txt", "s\n")
        sh(self.dir, "add", "staged.txt")
        ch = self.by_path()
        self.assertEqual((ch["a.txt"].added, ch["a.txt"].removed, ch["a.txt"].status), (2, 1, "Modified"))
        self.assertEqual(ch["del.txt"].status, "Deleted")
        self.assertEqual(ch["del.txt"].removed, 2)
        self.assertEqual(ch["new name.txt"].status, "Renamed")
        self.assertEqual(ch["new name.txt"].orig_path, "old name [1].txt")
        self.assertEqual((ch["new name.txt"].added, ch["new name.txt"].removed), (0, 0))
        self.assertEqual((ch["staged.txt"].status, ch["staged.txt"].added), ("Added", 1))

    def test_binary(self):
        (self.dir / "b.bin").write_bytes(b"\0\1\2")
        self.assertIsNone(self.by_path()["b.bin"].added)
        self.commit_all()
        (self.dir / "b.bin").write_bytes(b"\0\1\3")
        self.assertIsNone(self.by_path()["b.bin"].added)

    def test_discard(self):
        self.write("mod.txt", "1\n")
        self.write("del.txt", "d\n")
        self.write("old [1].txt", "a\nb\nc\n")
        self.write("keep.txt", "k\n")
        self.commit_all()
        self.write("mod.txt", "staged\n")
        sh(self.dir, "add", "mod.txt")
        self.write("mod.txt", "unstaged\n")
        (self.dir / "del.txt").unlink()
        sh(self.dir, "mv", "old [1].txt", "new.txt")
        self.write("added.txt", "n\n")
        sh(self.dir, "add", "added.txt")
        self.write("keep.txt", "changed\n")
        ch = self.by_path()
        self.repo.discard([ch[p] for p in ("mod.txt", "del.txt", "new.txt", "added.txt")])
        self.assertEqual({p: c.status for p, c in self.by_path().items()},
                         {"added.txt": "Unversioned", "keep.txt": "Modified"})
        self.assertEqual((self.dir / "mod.txt").read_text(), "1\n")
        self.assertTrue((self.dir / "old [1].txt").exists())
        self.assertFalse((self.dir / "new.txt").exists())

    def test_discard_added_in_unborn_repo(self):
        self.write("a.txt", "1\n")
        sh(self.dir, "add", "a.txt")
        self.repo.discard([self.by_path()["a.txt"]])
        self.assertEqual(self.by_path()["a.txt"].status, "Unversioned")

    def test_delete_untracked(self):
        self.write("sub/a [1].txt", "1\n")
        self.write("b.txt", "1\n")
        ch = self.by_path()
        self.repo.delete_untracked([ch["sub/a [1].txt"]])
        self.assertEqual(set(self.by_path()), {"b.txt"})
        sh(self.dir, "add", "b.txt")  # tracked since the list was made: must survive
        with self.assertRaises(GitError):
            self.repo.delete_untracked([ch["b.txt"]])
        self.assertTrue((self.dir / "b.txt").exists())

    def test_pathspec_scope_and_hide_untracked(self):
        self.write("a/x.txt", "1\n")
        self.write("b/y.txt", "1\n")
        self.commit_all()
        self.write("a/x.txt", "2\n")
        self.write("b/y.txt", "2\n")
        self.write("a/new.txt", "n\n")
        self.assertEqual(set(self.by_path(pathspecs=["a"])), {"a/x.txt", "a/new.txt"})
        self.assertEqual(set(self.by_path(pathspecs=["a"], untracked=False)), {"a/x.txt"})

    def test_commit_only_selected_and_keep_other_staged(self):
        self.write("a.txt", "a\n")
        self.write("b.txt", "b\n")
        self.commit_all()
        self.write("a.txt", "a2\n")
        self.write("b.txt", "b2\n")
        sh(self.dir, "add", "b.txt")
        self.write("new*.txt", "n\n")
        ch = self.by_path()
        self.repo.commit("msg", [ch["a.txt"], ch["new*.txt"]])
        files = self.repo.git("show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(sorted(files), ["a.txt", "new*.txt"])
        # b.txt is still staged, not committed
        self.assertEqual(self.repo.git("diff", "--cached", "--name-only").split(), ["b.txt"])

    def test_commit_rename_and_delete(self):
        self.write("old.txt", "x\n")
        self.write("gone.txt", "g\n")
        self.commit_all()
        sh(self.dir, "mv", "old.txt", "new.txt")
        (self.dir / "gone.txt").unlink()
        self.repo.commit("rename", self.repo.changes())
        self.assertEqual(self.repo.changes(), [])
        self.assertEqual(self.repo.git("ls-files").split(), ["new.txt"])

    def test_first_commit_in_unborn_repo(self):
        self.write("a.txt", "a\n")
        self.repo.commit("first", self.repo.changes())
        self.assertEqual(self.repo.last_message(), "first")

    def test_commit_to_new_branch(self):
        self.write("a.txt", "a\n")
        self.commit_all()
        self.write("a.txt", "b\n")
        self.repo.commit("on branch", self.repo.changes(), new_branch="feature/x")
        self.assertEqual(self.repo.current_branch(), "feature/x")
        self.assertEqual(self.repo.git("log", "-1", "--format=%s", "main").strip(), "init")
        with self.assertRaises(GitError):
            self.repo.commit("again", [], amend=True, new_branch="feature/x")
        with self.assertRaises(GitError):
            self.repo.commit("bad", [], amend=True, new_branch="bad..name")

    def test_amend_message_only(self):
        self.write("a.txt", "a\n")
        self.commit_all("old msg")
        self.write("a.txt", "dirty\n")
        self.repo.commit("new msg", [], amend=True)
        self.assertEqual(self.repo.last_message(), "new msg")
        self.assertEqual(self.repo.git("rev-list", "--count", "HEAD").strip(), "1")
        self.assertIn("a.txt", self.by_path())  # working change not committed

    def test_discover_and_relpath(self):
        self.write("sub/f.txt", "x\n")
        repo = Repo.discover(self.dir / "sub" / "f.txt")
        self.assertEqual(repo.root.resolve(), self.dir.resolve())
        self.assertEqual(repo.relpath(self.dir / "sub"), "sub")
        self.assertEqual(repo.relpath(self.dir), ".")
        with tempfile.TemporaryDirectory() as other, self.assertRaises(GitError):
            Repo.discover(other)

    def test_diff_text(self):
        self.write("a.txt", "a\n")
        self.commit_all()
        self.write("a.txt", "b\n")
        self.write("u.txt", "u\n")
        ch = self.by_path()
        self.assertIn("+b", self.repo.diff_text(ch["a.txt"]))
        self.assertIn("+u", self.repo.diff_text(ch["u.txt"]))


if __name__ == "__main__":
    unittest.main()
