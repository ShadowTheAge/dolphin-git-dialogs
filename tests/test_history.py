import unittest

from gitlog.history import (GraphBuilder, LogQuery, commit_diff, commit_files, diff_stats, parse_refs,
                            stream_files, stream_log)
from tests.test_git import RepoFixture, sh


class ParseRefsTest(unittest.TestCase):
    def test_kinds_and_current(self):
        refs = parse_refs("HEAD -> refs/heads/main, tag: refs/tags/v1, refs/remotes/origin/main, "
                          "refs/remotes/origin/HEAD, refs/heads/feat")
        self.assertEqual([(r.kind, r.name, r.current) for r in refs], [
            ("head", "main", True), ("head", "feat", False),
            ("remote", "origin/main", False), ("tag", "v1", False)])

    def test_detached(self):
        self.assertEqual([(r.kind, r.name) for r in parse_refs("HEAD")], [("HEAD", "HEAD")])


class GraphTest(unittest.TestCase):
    def test_linear(self):
        g = GraphBuilder()
        rows = [g.add("c", ["b"]), g.add("b", ["a"]), g.add("a", [])]
        self.assertEqual([r.col for r in rows], [0, 0, 0])
        self.assertEqual(rows[0].up, [])
        self.assertEqual(rows[1].up, [(0, 0)])
        self.assertEqual(rows[2].down, [])

    def test_merge_and_fork(self):
        #   m        merge of x (main) and y (side)
        #   |\
        #   x |
        #   | y
        #   |/
        #   a
        g = GraphBuilder()
        m = g.add("m", ["x", "y"])
        self.assertEqual((m.col, sorted(m.down)), (0, [(0, 0), (0, 1)]))
        x = g.add("x", ["a"])
        self.assertEqual((x.col, sorted(x.down)), (0, [(0, 0), (1, 1)]))
        y = g.add("y", ["a"])  # first parent already expected in lane 0: joins it
        self.assertEqual((y.col, y.down), (1, [(1, 0), (0, 0)]))
        a = g.add("a", [])
        self.assertEqual((a.col, a.up), (0, [(0, 0)]))
        self.assertEqual(g.lanes, [])

    def test_merge_into_existing_lane_keeps_its_line(self):
        g = GraphBuilder()
        g.add("t1", ["p"])         # lane 0 waits for p
        g.add("t2", ["q"])         # lane 1 waits for q
        r = g.add("q", ["r", "p"]) # merge whose 2nd parent p is lane 0
        self.assertIn((0, 0), r.down)   # lane 0 continues
        self.assertIn((1, 0), r.down)   # and q links into it


class GraphOrderTest(unittest.TestCase):
    def test_parent_shown_before_child_does_not_leave_dangling_lane(self):
        g = GraphBuilder()
        g.add("p", [])          # clock skew: parent first
        c = g.add("c", ["p"])
        self.assertEqual(c.down, [])
        self.assertEqual(g.lanes, [])


class HistoryRepoTest(RepoFixture):
    def make_history(self):
        self.write("a.txt", "1\n")
        self.commit_all("first")
        sh(self.dir, "switch", "-q", "-c", "side")
        self.write("side.txt", "s\n")
        self.commit_all("on side")
        sh(self.dir, "switch", "-q", "main")
        self.write("sub/b.txt", "b\n")
        self.commit_all("add b")
        sh(self.dir, "merge", "-q", "--no-ff", "-m", "merge side", "side")
        self.write("a.txt", "1\n2\n")
        self.commit_all("touch a")

    def load(self, **kw):
        q = LogQuery(pathspecs=kw.get("pathspecs", []), all_branches=kw.get("all_branches", False),
                     limit=kw.get("limit"))
        return [c for b in stream_log(self.repo, q, batch=2) for c in b]

    def test_full_log_with_graph(self):
        self.make_history()
        commits = self.load()
        self.assertEqual([c.subject for c in commits][0], "touch a")
        self.assertEqual(len(commits), 5)
        merge = next(c for c in commits if c.subject == "merge side")
        self.assertEqual(len(merge.parents), 2)
        self.assertTrue(all(c.graph is not None for c in commits))
        self.assertEqual(commits[0].refs[0].name, "main")

    def test_path_scope_and_limit(self):
        self.make_history()
        self.assertEqual([c.subject for c in self.load(pathspecs=["sub"])], ["add b"])
        self.assertEqual([c.subject for c in self.load(pathspecs=["a.txt"])], ["touch a", "first"])
        # rewritten parents keep the scoped graph connected
        scoped = self.load(pathspecs=["a.txt"])
        self.assertEqual(scoped[0].parents, [scoped[1].sha])
        self.assertEqual(len(self.load(limit=2)), 2)

    def test_all_branches(self):
        self.make_history()
        sh(self.dir, "switch", "-q", "-c", "other", "HEAD~2")
        self.write("o.txt", "o\n")
        self.commit_all("other work")
        sh(self.dir, "switch", "-q", "main")
        self.assertNotIn("other work", [c.subject for c in self.load()])
        self.assertIn("other work", [c.subject for c in self.load(all_branches=True)])

    def test_commit_files_and_diff(self):
        self.make_history()
        head = self.repo.git("rev-parse", "HEAD").strip()
        files = commit_files(self.repo, head)
        self.assertEqual([(f.path, f.status, f.added, f.removed) for f in files], [("a.txt", "M", 1, 0)])
        self.assertIn("+2", commit_diff(self.repo, head, ["a.txt"])[0])
        merge = self.repo.git("rev-parse", "HEAD~1").strip()
        self.assertEqual([f.path for f in commit_files(self.repo, merge)], ["side.txt"])

    def test_commit_files_rename_and_binary(self):
        self.write("old.txt", "1\n2\n3\n")
        self.commit_all("one")
        sh(self.dir, "mv", "old.txt", "new.txt")
        (self.dir / "img.bin").write_bytes(b"\0\1")
        self.write("x.txt", "x\n")
        self.commit_all("two")
        files = {f.path: f for f in commit_files(self.repo, "HEAD")}
        self.assertEqual((files["new.txt"].status, files["new.txt"].orig_path), ("R", "old.txt"))
        self.assertEqual((files["new.txt"].added, files["new.txt"].removed), (0, 0))
        self.assertEqual((files["img.bin"].status, files["img.bin"].added), ("A", None))
        self.assertEqual((files["x.txt"].added, files["x.txt"].removed), (1, 0))

    def test_diff_stats_match_numstat(self):
        self.write("old.txt", "1\n2\n3\n4\n5\n6\n7\n8\n")
        self.write("gone.txt", "-- not a header\n--- tricky\n")
        self.write("my file.txt", "a\n")
        self.commit_all("one")
        self.write("old.txt", "1\n2\n3\n4\n5\n6\n7\nEIGHT\n+++ x\n")
        sh(self.dir, "mv", "old.txt", "new.txt")
        (self.dir / "gone.txt").unlink()
        self.write("my file.txt", "b\n")
        (self.dir / "img.bin").write_bytes(b"\0\1")
        self.commit_all("two")
        expected = {f.path: (f.added, f.removed) for f in commit_files(self.repo, "HEAD")}
        text, truncated = commit_diff(self.repo, "HEAD")
        self.assertFalse(truncated)
        self.assertEqual(diff_stats(text), expected)

    def test_commit_diff_truncates(self):
        self.write("big.txt", "x" * 50 + "\n" * 1)
        self.commit_all("one")
        self.write("big.txt", "".join(f"line {i}\n" for i in range(5000)))
        self.commit_all("two")
        text, truncated = commit_diff(self.repo, "HEAD", max_bytes=2000)
        self.assertTrue(truncated)
        self.assertLess(len(text), 2200)

    def test_stream_files(self):
        self.make_history()
        files = dict(stream_files(self.repo, LogQuery([], False, None)))
        self.assertEqual(len(files), 5)
        head = self.repo.git("rev-parse", "HEAD").strip()
        self.assertEqual(files[head], "a.txt")

    def test_unborn_repo_has_no_history(self):
        self.assertEqual(self.load(), [])


if __name__ == "__main__":
    unittest.main()
