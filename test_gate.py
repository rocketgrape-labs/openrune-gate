"""python3 -m unittest test_gate: review() on a throwaway repo shaped like the gate's clone (origin/main = upstream)."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from gate import review

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/opt/homebrew/bin"}


class Review(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = self.dir.name
        self.git("init", "-q", "-b", "main")
        self.commit("content/a.kt", "fun a() = 1\n", "Base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def tearDown(self):
        self.dir.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], check=True, capture_output=True, text=True, env=ENV).stdout

    def commit(self, path, text, msg):
        f = Path(self.repo, path)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        self.git("add", path)
        self.git("commit", "-q", "-m", msg)

    def tag(self, text, name="ready/x"):
        self.git("tag", "-a", name, "-m", text)
        return review(self.repo, name)

    def test_clean_change_passes(self):
        self.commit("content/b.kt", "fun b() = 2\n", "Add Grace's shop stock\n\nlive capture, rev 242; rsprox.net #96, rev 227")
        self.assertEqual(self.tag("Add Grace's shop stock\n\nlive capture, rev 242.\nSee https://github.com/OpenRune/OpenRune-Server/pull/498"), [])

    def test_recording_id_in_commit_message(self):
        self.commit("content/b.kt", "x\n", "Fix\n\nfrom 20261031T154017-df49f48@3581")
        self.assertEqual(self.tag("Fix"), ["recording id in commit messages"])

    def test_private_names_in_tag_text(self):
        self.commit("content/b.kt", "x\n", "Fix")
        fails = self.tag("Fix\n\nCloses #173 from openrune-custom, auto:review, /Users/macstudio/x")
        for f in ["private queue repo name in tag text", "local path in tag text", "machine name in tag text",
                  "queue label in tag text", "issue reference #N (link upstream PRs by URL) in tag text"]:
            self.assertIn(f, fails)

    def test_hash_numbers_in_code_are_fine_but_paths_are_not(self):
        self.commit("content/b.kt", 'val c = "#123456"\nval p = "/Users/me/x"\n', "Fix")
        self.assertEqual(self.tag("Fix"), ["local path in added lines"])

    def test_protected_paths(self):
        self.commit("AGENTS.md", "x\n", "Fix")
        self.commit(".github/workflows/x.yml", "x\n", "Fix")
        self.commit("content/build.gradle.kts", "x\n", "Module build file is fine")
        self.assertEqual(self.tag("Fix"), ["protected paths: .github/workflows/x.yml, AGENTS.md"])

    def test_lightweight_tag_and_empty_branch(self):
        self.git("tag", "ready/light")
        self.assertEqual(review(self.repo, "ready/light"), ["tag is not annotated (no text)"])
        self.assertEqual(self.tag("Nothing", "ready/empty"), ["no commits on top of upstream main"])


if __name__ == "__main__":
    unittest.main()
