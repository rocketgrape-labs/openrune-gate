"""python3 -m unittest test_gate: review() on a throwaway repo shaped like the gate's clone (origin/main = upstream)."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from gate import check_fails, replaced_prs, review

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

    def test_upstream_kotlin_rules_on_added_lines(self):
        self.commit("content/b.kt", 'val s = "seq.human_stage_$stage"\nrunClientScript(1508)\n// see https://oldschool.runescape.wiki/w/Herb\n', "Fix")
        self.assertEqual(self.tag("Fix"), ["gameval symbol built from a template (list every full symbol) in added Kotlin",
                                           "runClientScript with a numeric id (use a clientscript gameval) in added Kotlin",
                                           "URL in a code comment (sources go in the commit and PR text) in added Kotlin"])

    def test_kotlin_rules_allow_full_symbols_and_program_urls(self):
        self.commit("content/b.kt", 'val s = "seq.human_stage_1"\nrunClientScript(clientscript.bankmain_init)\n'
                    'val u = "https://example.org"\nplayer.mes("Stage $stage")\n', "Fix")
        self.commit("docs/notes.md", "// see https://oldschool.runescape.wiki\n", "Docs may cite")
        self.assertEqual(self.tag("Fix"), [])

    def test_merged_gamevals_files_are_protected(self):
        self.commit(".data/gamevals/varbit.rscm", "x=1\n", "Fix")
        self.assertEqual(self.tag("Fix"), ["protected paths: .data/gamevals/varbit.rscm"])

    def test_comment_urls_trailing_and_in_block_comments(self):
        for i, code in enumerate(['val x = 1 // https://oldschool.runescape.wiki/w/Herb\n',
                                  '/*\n see\n https://oldschool.runescape.wiki/w/Herb\n*/\nval x = 1\n',
                                  '/** Marks of grace.\n * https://oldschool.runescape.wiki/w/Mark\n */\nval x = 1\n']):
            self.commit(f"content/c{i}.kt", code, "Fix")
            self.assertEqual(self.tag("Fix", f"ready/c{i}"), ["URL in a code comment (sources go in the commit and PR text) in added Kotlin"], code)

    def test_comment_url_rule_skips_strings_and_old_lines(self):
        self.commit("content/a.kt", "// https://old.example/kept\nfun a() = 1\n", "Base with a legacy comment URL")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("content/a.kt", '// https://old.example/kept\nfun a() = 1\nval u = "see https://a.org and https://b.org" // why: menu order\n', "Fix")
        self.assertEqual(self.tag("Fix"), [])

    def test_images_only_from_fork_media_releases(self):
        self.commit("content/b.kt", "fun b() = 2\n", "Fix")
        ok = "![guam](https://github.com/eaglepurerocketgrape/openrune-upstream/releases/download/media-herb-cleaning/guam-20261207T203154Z.png)"
        self.assertEqual(self.tag(f"Fix\n\n{ok}", "ready/ok"), [])
        for i, bad in enumerate(["![g](https://raw.githubusercontent.com/eaglepurerocketgrape/openrune-upstream/media/g.png)",
                                 '<img width="300" src="https://i.imgur.com/x.png">',
                                 "![g](https://github.com/someone/repo/releases/download/media-x/g.png)"]):
            self.assertEqual(self.tag(f"Fix\n\n{ok}\n{bad}", f"ready/bad{i}"),
                             ["image not uploaded with media-upload (fork release media-*) in tag text"], bad)

    def test_run_ids_rejected_outside_media_urls(self):
        self.commit("content/b.kt", "fun b() = 2\n", "Fix")
        self.assertEqual(self.tag("Fix\n\nEvidence reused from builder run `20261208T113042Z`."), ["autopilot run id in tag text"])
        url = "https://github.com/eaglepurerocketgrape/openrune-upstream/releases/download/media-x/shot-20261208T113042Z.png"
        self.assertEqual(self.tag(f"Fix\n\n![shop]({url})", "ready/m"), [])

    def test_added_line_starting_with_plus_plus_is_still_checked(self):
        self.commit("content/b.kt", "fun b() = 2\n", "Fix")
        self.commit("notes.md", "++ Rare-drop roll order checked against 20990101T000000-abcdef0@1.\n", "Notes")
        self.assertEqual(self.tag("Fix", "ready/pp"), ["recording id in added lines"])

    def test_attribute_keys_shortcut_tags_and_content_markdown(self):
        self.commit("content/m/README.md", "x\n", "Add notes")
        self.commit("content/b.kt", 'val k = AttributeKey<Int>("poison_until")\nval o = AttributeKey<Npc>("target")\n'
                    "fun b() = 2 // shortcut: no cap, add one later\n", "Fix")
        self.assertEqual(self.tag("Fix"), ["primitive AttributeKey (basic state goes in varbits/varps) in added Kotlin",
                                           "shortcut:/ponytail: comment (use TODO: or UNVERIFIED:) in added Kotlin",
                                           "Markdown file in a content module: content/m/README.md"])

    def test_commit_body_wrapped_at_72(self):
        self.commit("content/b.kt", "fun b() = 2\n", "Fix\n\n" + "w" * 72 + "\nhttps://oldschool.runescape.wiki/w/" + "x" * 60)
        self.assertEqual(self.tag("Fix"), [])
        self.commit("content/c.kt", "fun c() = 2\n", "Fix c\n\n" + "w" * 73)
        self.assertEqual(self.tag("Fix", "ready/long"), ["1 commit body line(s) over 72 chars"])


class CheckFails(unittest.TestCase):
    OK = {"format": "success", "gameval-conflicts": "success", "gamevals": "success", "assemble": "success", "boot": "success"}

    def test_baseline_failures_are_ignored_new_ones_are_not(self):
        base = ["a.T.one"]
        self.assertEqual(check_fails({**self.OK, "tests": "failure", "failed-tests": '["a.T.one"]'}, base), [])
        self.assertEqual(check_fails({**self.OK, "tests": "failure", "failed-tests": '["a.T.one", "b.T.two"]'}, base),
                         ["new failing tests: b.T.two"])

    def test_failed_tests_without_results_or_baseline_fail(self):
        self.assertEqual(check_fails({**self.OK, "tests": "failure", "failed-tests": "[]"}, []), ["tests failure (no test results)"])
        self.assertEqual(check_fails({**self.OK, "tests": "failure", "failed-tests": '["a.T.one"]'}, None),
                         ["tests failure; no baseline to compare with"])

    def test_other_checks_and_skipped_tests(self):
        self.assertEqual(check_fails({**self.OK, "assemble": "failure", "boot": "skipped", "tests": "skipped"}, []),
                         ["assemble failure", "boot skipped"])
        self.assertEqual(check_fails({**self.OK, "tests": "skipped"}, []), ["tests skipped"])
        self.assertEqual(check_fails({**self.OK, "tests": "success", "failed-tests": "[]"}, None), [])


class ReplacedPrs(unittest.TestCase):
    def test_only_upstream_urls_on_the_replaces_line(self):
        body = ("## Summary\n\nFixes https://github.com/OpenRune/OpenRune-Server/pull/5 elsewhere\n"
                "Replaces: https://github.com/OpenRune/OpenRune-Server/pull/527, "
                "https://github.com/OpenRune/OpenRune-Server/pull/529 https://github.com/Other/Repo/pull/1\n")
        self.assertEqual(replaced_prs(body), ["527", "529"])
        self.assertEqual(replaced_prs("no line https://github.com/OpenRune/OpenRune-Server/pull/5"), [])


if __name__ == "__main__":
    unittest.main()
