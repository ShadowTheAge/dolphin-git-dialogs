import tempfile
from pathlib import Path

from gitlog import difftool
from gitlog.difftool import commit_args, find_tool, launch, worktree_args
from tests.test_git import RepoFixture, sh


class DifftoolTest(RepoFixture):
    """A fake difftool records what git hands to the tool: old/new contents, or folder listings."""

    def setUp(self):
        super().setUp()
        self.log = Path(tempfile.mkdtemp()) / "log"
        cmd = ('{ if [ -d "$REMOTE" ]; then echo DIR; (cd "$LOCAL" && find . -type f -o -type l | sort); '
               'echo ==; (cd "$REMOTE" && find . -type f -o -type l | sort); '
               'else echo "$(cat "$LOCAL") || $(cat "$REMOTE")"; fi; } >> ' + str(self.log))
        sh(self.dir, "config", "difftool.fake.cmd", cmd)
        sh(self.dir, "config", "diff.tool", "fake")

    def diff(self, args):
        p = launch(self.repo, "fake", args)
        self.assertTrue(difftool.exit_ok(args, p.wait(10)), p.stderr.read().decode())
        return self.log.read_text().strip() if self.log.exists() else ""

    def test_find_tool(self):
        self.assertEqual(find_tool(self.repo), "fake")
        sh(self.dir, "config", "diff.guitool", "vimdiff")    # needs a terminal: skipped
        self.assertEqual(find_tool(self.repo), "fake")
        sh(self.dir, "config", "diff.tool", "nvimdiff")
        self.assertNotIn(find_tool(self.repo), ("vimdiff", "nvimdiff"))
        orig = difftool.shutil.which
        difftool.shutil.which = lambda _b: None             # nothing installed
        try:
            self.assertIsNone(find_tool(self.repo))
        finally:
            difftool.shutil.which = orig

    def test_worktree_modified_and_untracked(self):
        self.write("a.txt", "old")
        self.commit_all()
        self.write("a.txt", "new")
        self.assertEqual(self.diff(worktree_args(self.repo, ["a.txt"])), "old || new")
        self.log.unlink()
        self.write("u.txt", "fresh")
        self.assertEqual(self.diff(worktree_args(self.repo, ["u.txt"], untracked=True)), "|| fresh")

    def test_unborn_repo_and_staged_rename(self):
        self.write("a b.txt", "first")
        sh(self.dir, "add", "-A")
        self.assertEqual(self.diff(worktree_args(self.repo, ["a b.txt"])), "|| first")
        self.log.unlink()
        self.commit_all()
        sh(self.dir, "mv", "a b.txt", "c.txt")
        self.write("c.txt", "first")
        ch = {c.path: c for c in self.repo.changes()}["c.txt"]
        self.assertEqual(ch.commit_paths(), ["c.txt", "a b.txt"])
        self.assertEqual(self.diff(worktree_args(self.repo, ch.commit_paths())), "first || first")  # one pair
        self.log.unlink()
        self.write("d.txt", "d")
        sh(self.dir, "add", "d.txt")
        out = self.diff(worktree_args(self.repo, ["c.txt", "a b.txt", "d.txt"], dir_diff=True))
        self.assertEqual(out.split("==")[1].split(), ["./c.txt", "./d.txt"])

    def test_commit_single_file_root_merge_and_dir(self):
        self.write("a.txt", "1")
        self.commit_all("root")
        root = self.repo.git("rev-parse", "HEAD").strip()
        self.assertEqual(self.diff(commit_args(root, [], ["a.txt"], False)), "|| 1")
        self.log.unlink()
        sh(self.dir, "switch", "-q", "-c", "side")
        self.write("b.txt", "side")
        self.commit_all("side")
        sh(self.dir, "switch", "-q", "main")
        self.write("a.txt", "2")
        self.write("c.txt", "c")
        self.commit_all("main")
        sh(self.dir, "merge", "-q", "--no-ff", "-m", "merge", "side")
        merge = self.repo.git("rev-parse", "HEAD").strip()
        parents = self.repo.git("rev-parse", "HEAD^1", "HEAD^2").split()
        # against the first parent: only side's file changed
        self.assertEqual(self.diff(commit_args(merge, parents, ["b.txt"], False)), "|| side")
        self.log.unlink()
        prev = self.repo.git("rev-parse", "HEAD^1").strip()
        out = self.diff(commit_args(prev, [root], None, True))
        self.assertTrue(out.startswith("DIR"), out)
        self.assertEqual(out.split("==")[1].split(), ["./a.txt", "./c.txt"])
