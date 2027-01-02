"""python3 -m unittest test_gate: review() on a throwaway repo shaped like the gate's clone (origin/main = upstream)."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gate
from gate import CACHE_BOX_FAIL, OUTAGE_FAIL, WIKI_FAIL, UPSTREAM, check_fails, dependency_outage, failed_tasks, fixed, issue, open_or_update, pick, publish, replaced_prs, reverse_lookup_added, review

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
        self.git("tag", "-a", "--cleanup=verbatim", name, "-m", text)  # keep "## " headings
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

    def test_const_val_names_on_added_lines(self):
        self.commit("api/config/src/main/kotlin/Constants.kt", "const val dm_default = 1\n", "Legacy holder")
        self.commit("content/a.kt", "private const val MAX_HITS = 3\nval started = 1\n", "Fix")
        self.assertEqual(self.tag("Fix", "ready/ok"), [])
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("content/a.kt", "private const val MAX_HITS = 3\nconst val Started = 1\n", "Fix")
        self.assertEqual(self.tag("Fix", "ready/bad"), ["const val not in SCREAMING_SNAKE_CASE in added Kotlin"])

    def test_crlf_conversion_uses_tagged_blob_not_worktree(self):
        self.commit("content/a.kt", "fun a() = 1\r\n", "Change line endings")
        Path(self.repo, "content/a.kt").write_text("fun a() = 1\n")
        self.assertEqual(self.tag("Fix"), ["CRLF in added Kotlin (use LF)"])

    def test_crlf_only_on_new_kotlin_lines(self):
        self.commit("content/a.kt", "fun a() = 1\r\n", "Legacy CRLF")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("content/a.kt", "fun a() = 1\r\nfun b() = 2\n", "Add LF")
        self.commit("data.csv", "a,b\r\n", "Other format")
        self.assertEqual(self.tag("Fix", "ready/ok"), [])
        self.commit("content/config.kts", "val a = 1\nval b = 2\r\n", "Mixed endings")
        self.assertEqual(self.tag("Fix", "ready/bad"), ["CRLF in added Kotlin (use LF)"])

    def test_crlf_uses_git_line_numbers_after_embedded_separators(self):
        base = 'val a = "one\u2028two\fthree"\nval b = 2\r\n'
        self.commit("content/a.kt", base, "Legacy CRLF")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("content/a.kt", base + "val c = 3\nval d = 4\n", "Add LF")
        self.assertEqual(self.tag("Fix", "ready/ok"), [])
        self.commit("content/a.kt", base + "val c = 3\r\n", "Add CRLF")
        self.assertEqual(self.tag("Fix", "ready/bad"), ["CRLF in added Kotlin (use LF)"])

    def test_kotlin_rules_allow_full_symbols_and_program_urls(self):
        self.commit("content/b.kt", 'val s = "seq.human_stage_1"\nrunClientScript(clientscript.bankmain_init)\n'
                    'val u = "https://example.org"\nplayer.mes("Stage $stage")\n', "Fix")
        self.commit("docs/notes.md", "// see https://oldschool.runescape.wiki\n", "Docs may cite")
        self.assertEqual(self.tag("Fix"), [])

    def test_moves_are_seen_from_both_paths(self):
        self.commit("PROGRESS.md", "x\n", "Base")
        self.commit("docs/note.md", "y\n", "Base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("mv", "PROGRESS.md", "docs/PROGRESS.md")
        self.git("mv", "docs/note.md", "content/note.md")
        self.git("commit", "-q", "-m", "Fix")
        self.assertEqual(self.tag("Fix"), ["Markdown file in a content module: content/note.md", "protected paths: PROGRESS.md"])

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

    def test_new_cheat_commands_need_rights(self):
        self.commit("content/a.kt", 'fun a() = 1\nonCommand("star") {\n    desc = "Spawn a star"\n    cheat { spawn() }\n}\n', "Base with an open cheat")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("content/a.kt", 'fun a() = 1\nonCommand("star") {\n    desc = "Spawn a star"\n    cheat { spawn(2) }\n}\n', "Edit an old cheat's body")
        self.commit("content/b.kt", 'onCommand("ok") {\n    requiredRights = Rights.ADMINISTRATOR\n    cheat {}\n}\n'
                    'onCommand("tele", "Teleport", ::tele) { invalidArgs = "y" }\n', "Add protected cheats")
        self.assertEqual(self.tag("Fix", "ready/ok"), [])
        self.commit("content/c.kt", 'onCommand("bots") {\n    desc = "Spawn bots"\n    cheat { spawnBots() }\n}\n', "Add an open cheat")
        self.assertEqual(self.tag("Fix", "ready/bad"), ["cheat command without requiredRights (any player could run it) in added Kotlin"])

    def test_new_tsv_tables_only_in_content_main_resources(self):
        self.commit("content/m/src/main/resources/old.tsv", "a\tb\n" * 20, "Base with a legacy table")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("content/m/src/main/resources/old.tsv", "a\tb\n" * 20 + "a\tc\n", "Edit a legacy table")
        self.git("mv", "content/m/src/main/resources/old.tsv", "content/m/src/main/resources/moved.tsv")
        self.git("commit", "-q", "-m", "Move it")
        self.commit("content/m/src/test/resources/fixture.tsv", "x\n", "Test fixture")
        self.commit("docs/data.tsv", "x\n", "Elsewhere")
        self.commit("content/m/src/main/resources/data.csv", "x\n", "Other format")
        self.assertEqual(self.tag("Fix", "ready/ok"), [])
        self.commit("content/m/src/main/resources/m/hazards.tsv", "x\n", "Add a table")
        self.assertEqual(self.tag("Fix", "ready/bad"),
                         ["new TSV gameplay table in a content module (use cache pack enums or dbtables): content/m/src/main/resources/m/hazards.tsv"])

    def test_cs2_added_or_modified_is_flagged_unchanged_and_deleted_are_not(self):
        self.commit("content/p/pack/cs2/old.cs2", "a\n", "Base script")
        self.commit("content/p/pack/cs2/gone.cs2", "a\n", "Base script 2")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("rm", "-q", "content/p/pack/cs2/gone.cs2")
        self.git("commit", "-q", "-m", "Delete")
        self.assertEqual(self.tag("Fix", "ready/ok"), [])
        self.commit("content/p/pack/cs2/old.cs2", "b\n", "Edit")
        self.assertEqual(self.tag("Fix", "ready/bad"),
                         ["CS2 client script added or modified (client scripts belong in OpenRune/OpenRune-FileStore): content/p/pack/cs2/old.cs2"])

    def test_direct_rscm_reverse_lookup_in_new_content_code(self):
        self.commit("content/old.kt", "val a = RSCM.getReverseMapping(T, 1)\n", "Old call")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("content/old.kt", "val a = RSCM.getReverseMapping(T, 1)\nval b = 2\n", "Unrelated edit")
        self.commit("content/m/src/test/kotlin/T.kt", "val t = RSCM.getReverseMapping(T, 1)\n", "Test use")
        self.commit("content/n.kt", "val n = obj.gameval\nfun getReverseMapping(x: Int) = x\nval m = getReverseMapping(1)\n", "Local fun")
        self.assertEqual(self.tag("Fix", "ready/ok"), [])
        self.commit("content/p.kt", "import org.rsmod.RSCM.getReverseMapping as rev\nval n = rev(T, 1)\n", "Alias")
        self.assertEqual(self.tag("Fix", "ready/bad"),
                         ["direct RSCM.getReverseMapping call in content (first lookup scans the table; use typed APIs or the definition's gameval) in added Kotlin"])

    def test_rscm_reverse_lookup_forms(self):
        alias = "import dev.openrune.rscm.RSCM as Rscm\n"
        for text, added in [
            (alias, "loot.item = Rscm.getReverseMapping(RSCMType.OBJ, id)"),
            ("", "with(RSCM) { getReverseMapping(T, 1) }"),
            (alias, "with(Rscm) {\n  getReverseMapping(T, 1)\n}"),
            ("", "ids.map(RSCM::getReverseMapping)"),
            (alias, "ids.map(Rscm::getReverseMapping)"),
            ("", "val n = RSCM\n    .getReverseMapping(T, 1)"),
        ]:
            self.assertTrue(reverse_lookup_added(text, added), added)
        for text, added in [
            ("", "Rscm.getReverseMapping(T, 1)"),  # alias not imported
            ("", "with(other) { getReverseMapping(T, 1) }"),
            ("", "other.getReverseMapping(T, 1)"),
            (alias, "other.getReverseMapping(T, 1)"),
            ("", "val x = RSCM.getMapping(T)"),
        ]:
            self.assertFalse(reverse_lookup_added(text, added), added)

    def test_newly_duplicated_item_overlay(self):
        item = '[[item]]\nid = "obj.dart"\ninherit = "obj.dart"\n[item.params]\n"param.x" = 1\n\n'
        pack = "content/o/pack/src/main/resources/pack/configs/dart.toml"
        self.commit(".data/raw-cache/server/items.toml", item + '[[item]]\nid = "obj.old"\n\n', "Base items")
        self.commit("content/o/pack/src/main/resources/pack/configs/old.toml", '[[item]]\nid = "obj.old"\n', "Base dup")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("content/o/pack/src/main/resources/pack/configs/other.toml", '[[item]]\nid = "obj.fresh"\n', "Unique")
        self.assertEqual(self.tag("Fix", "ready/ok"), [])
        self.commit(pack, item, "Same overlay again")
        self.assertEqual(self.tag("Fix", "ready/bad"),
                         [f"duplicate item overlay (the packer keeps only the last): obj.dart in .data/raw-cache/server/items.toml, {pack}"])

    def test_base_scan_runs_once_and_only_for_duplicates(self):
        item = '[[item]]\nid = "obj.dart"\n'
        pack = "content/o/pack/src/main/resources/pack/configs/dart.toml"
        self.commit(".data/raw-cache/server/items.toml", item, "Base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.commit("content/x.kt", "fun x() = 1\n", "Unique")
        with patch("gate.duplicate_items", wraps=gate.duplicate_items) as scan:
            self.assertEqual(self.tag("Fix", "ready/ok"), [])
            self.assertEqual(scan.call_count, 1)  # tagged commit only; base skipped
            self.commit(pack, item, "Dup one")
            self.commit("content/o/pack/src/main/resources/pack/configs/b.toml", '[[item]]\nid = "obj.b"\n', "Dup two")
            self.commit("content/o/pack/src/main/resources/pack/configs/c.toml", '[[item]]\nid = "obj.b"\n', "Dup three")
            scan.reset_mock()
            self.assertEqual(len(self.tag("Fix", "ready/bad")), 1)
            self.assertEqual(scan.call_count, 2)  # once per tree, not once per duplicate id

    def test_wiki_source_in_summary_must_be_in_a_commit_body(self):
        wiki = "https://oldschool.runescape.wiki/w/Cow"
        tag = f"Fix\n\n## Summary\n\nRates per {wiki}#Drops.\n\n## Type of change\n\n- [x] Bug fix\n"
        self.commit("content/b.kt", "fun b() = 2\n", "Loot\n\nSource: " + wiki + "/")
        self.assertEqual(self.tag(tag, "ready/ok"), [])
        self.commit("content/c.kt", "fun c() = 2\n", "Other\n\nSource: https://oldschool.runescape.wiki/w/Hen")
        self.git("reset", "-q", "--hard", "HEAD~2")
        self.commit("content/c.kt", "fun c() = 2\n", "No source")
        self.assertEqual(self.tag(tag, "ready/bad"), [WIKI_FAIL])
        self.assertEqual(self.tag("Fix\n\n## Summary\n\nNo link.\n", "ready/none"), [])
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.commit("content/p/pack/src/main/resources/pack/configs/c.toml", "a = 1\n", "Data")
        self.assertEqual(self.tag(tag.replace("[x] Bug fix", "[x] Cache / gamevals / pack data"), "ready/cache"), [])

    def test_pack_toml_needs_the_cache_box(self):
        self.commit("content/g/src/main/resources/gamevals.toml", "a = 1\n", "Gameval")
        draft = "Fix\n\n## Summary\n\nx\n\n## Type of change\n\n- [x] Bug fix\n- [ ] Cache / gamevals / pack data\n"
        self.assertEqual(self.tag(draft, "ready/bad"), [CACHE_BOX_FAIL])
        self.assertEqual(self.tag(draft.replace("[ ] Cache", "[x] Cache"), "ready/ok"), [])
        self.assertEqual(self.tag("Reply text", "ready/reply"), [])  # a reply has no template
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.commit("content/b.kt", "fun b() = 2\n", "Code only")
        self.assertEqual(self.tag(draft, "ready/code"), [])

    def test_commit_body_wrapped_at_72(self):
        trailer = "Co-authored-by: Alex Perrin <44126061+AlexPerrin@users.noreply.github.com>"
        self.commit("content/b.kt", "fun b() = 2\n", "Fix\n\n" + "w" * 72 + "\nhttps://oldschool.runescape.wiki/w/" + "x" * 60
                    + "\n" + trailer + "\n" + trailer.swapcase())
        self.assertEqual(self.tag("Fix"), [])
        self.commit("content/c.kt", "fun c() = 2\n", "Fix c\n\n" + "w" * 73)
        self.assertEqual(self.tag("Fix", "ready/long"), ["1 commit body line(s) over 72 chars"])

    def test_long_coauthor_trailers_keep_private_text_and_path_checks(self):
        self.commit("AGENTS.md", "x\n", "Fix\n\nCo-authored-by: openrune-custom <" + "x" * 50 + "@example.org>")
        self.assertEqual(self.tag("Fix"), ["private queue repo name in commit messages", "protected paths: AGENTS.md"])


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

    def test_failed_task_without_test_results_is_never_waived(self):
        task = '[":content:areas:city:draynor:compileTestKotlin"]'
        self.assertEqual(check_fails({**self.OK, "tests": "failure", "failed-tests": "[]", "failed-tasks": task}, []),
                         ["task :content:areas:city:draynor:compileTestKotlin failed without test results"])
        # Upstream's own red test and red task waive neither.
        self.assertEqual(check_fails({**self.OK, "tests": "failure", "failed-tests": '["a.T.one"]', "failed-tasks": task},
                                     ["a.T.one"], [":content:areas:city:draynor:compileTestKotlin"]),
                         ["task :content:areas:city:draynor:compileTestKotlin failed without test results; upstream main fails it too"])

    def test_failed_tasks_skips_test_tasks_with_junit_failures(self):
        with tempfile.TemporaryDirectory() as root:
            case = '<testsuite><testcase classname="a.T" name="one"><failure/></testcase></testsuite>'
            for d in ("api/x/build/test-results/test", "content/y/pack/build/test-results/integration"):
                Path(root, d).mkdir(parents=True)
                Path(root, d, "r.xml").write_text(case)
            log = Path(root, "tests.log")
            log.write_text("> Task :api:x:test FAILED\n> Task :content:y:y-pack:integration FAILED\n"
                           "> Task :content:z:compileTestKotlin FAILED\n> Task :api:w:test FAILED\n"
                           "* What went wrong:\nExecution failed for task ':content:z:compileTestKotlin'.\n")
            self.assertEqual(failed_tasks(root, log), [":content:z:compileTestKotlin", ":api:w:test"])

    def test_dependency_outage_reads_gradles_refusal_line_only(self):
        with tempfile.TemporaryDirectory() as root:
            hit, other = Path(root, "hit.log"), Path(root, "other.log")
            hit.write_text("> Could not GET 'https://repo.maven.apache.org/maven2/org/jetbrains/kotlin/kotlin-stdlib/2.2.0/"
                           "kotlin-stdlib-2.2.0.pom'. Received status code 429 from server: Too Many Requests\n")
            other.write_text("expected status 429 but was 200\n> Could not resolve org.x:y:1.\n")
            self.assertTrue(dependency_outage(str(other), str(hit), str(Path(root, "missing.log"))))
            self.assertFalse(dependency_outage(str(other)))

    def test_dependency_download_read_timeouts_are_outages(self):
        with tempfile.TemporaryDirectory() as root:
            log = Path(root, "download.log")
            for method, newline in (("GET", "\n"), ("HEAD", "\r\n")):
                with self.subTest(method=method):
                    log.write_text(f"> Could not {method} 'https://repo.example/dependency.pom'.{newline}"
                                   f"   > Read timed out{newline}")
                    self.assertTrue(dependency_outage(str(log)))

    def test_jvm_memory_fault_is_an_outage(self):
        with tempfile.TemporaryDirectory() as root:
            log = Path(root, "tests.log")
            log.write_text("AccountSaveCoherenceTest > initializationError FAILED\n"
                           "    java.lang.IllegalStateException: Failed to pre-encode JS5 responses\n"
                           "        Caused by:\n"
                           "        java.lang.InternalError: a fault occurred in an unsafe memory access operation\n")
            self.assertTrue(dependency_outage(str(log)))
            log.write_text("FooTest > bar FAILED\n    java.nio.BufferOverflowException\n")
            self.assertFalse(dependency_outage(str(log)))

    def test_task_and_test_timeouts_are_not_download_outages(self):
        with tempfile.TemporaryDirectory() as root:
            log = Path(root, "task.log")
            for text in ("> Task :content:test FAILED\nRead timed out\n",
                         "> Could not GET 'https://repo.example/dependency.pom'. Received status code 404 from server\n"
                         "> Task :content:test FAILED\n   > Read timed out\n"):
                with self.subTest(text=text):
                    log.write_text(text)
                    self.assertFalse(dependency_outage(str(log)))

    def test_outage_leads_the_failures_and_never_fails_alone(self):
        self.assertEqual(check_fails({**self.OK, "format": "failure", "assemble": "failure", "tests": "skipped",
                                      "dependency-outage": "true"}, []),
                         [OUTAGE_FAIL, "assemble failure", "format failure"])
        self.assertEqual(check_fails({**self.OK, "tests": "success", "dependency-outage": "true"}, []), [])
        self.assertEqual(check_fails({**self.OK, "tests": "success", "dependency-outage": ""}, []), [])

    def test_other_checks_and_skipped_tests(self):
        self.assertEqual(check_fails({**self.OK, "assemble": "failure", "boot": "skipped", "tests": "skipped"}, []),
                         ["assemble failure", "boot skipped"])
        self.assertEqual(check_fails({**self.OK, "tests": "skipped"}, []), ["tests skipped"])
        self.assertEqual(check_fails({**self.OK, "tests": "success", "failed-tests": "[]"}, None), [])


class ReviewIdentity(unittest.TestCase):
    def test_comments_request_a_token_without_selecting_a_build(self):
        tags = {"comment/17-abc": "a"}
        with patch("gate.remote_tags", return_value=tags), patch("builtins.print") as output:
            pick()
            output.assert_called_once_with("comments=true")
            tags["ready/fix"] = "b"
            output.reset_mock()
            pick()
            self.assertEqual([c.args[0] for c in output.call_args_list], ["comments=true", "tag=ready/fix\nsha=b"])

    def test_only_reviews_and_corrections_use_the_app(self):
        sent = []

        def run(args, **kwargs):
            text = ""
            if args[0] == "gh":
                env = kwargs.get("env") or os.environ
                sent.append((" ".join(args[1:3]) if args[1] == "pr" else args[1], env["GH_TOKEN"]))
                if args[1:3] == ["pr", "list"]:
                    text = json.dumps([dict(number=18, url="url", headRepositoryOwner={"login": "eaglepurerocketgrape"})])
            return subprocess.CompletedProcess(args, 0, text)

        def git(repo, *args, **kwargs):
            if args == ("tag", "--list", "comment/*"):
                return "comment/17-abc\ncomment/17-abc-correction-issuecomment-1"
            if args[0] == "for-each-ref":
                return "tag\0Title\n\nBody"
            return ""

        env = dict(RUN_URL="run", FORK_DEPLOY_KEY="unused", GH_TOKEN="personal", TAG="", REVIEW_TOKEN="")
        with patch.dict(os.environ, env), patch("gate.git", side_effect=git), \
                patch("gate.subprocess.run", side_effect=run), patch("gate.delete_tag") as delete:
            publish()
            delete.assert_not_called()
            self.assertEqual(sent, [])
            os.environ["REVIEW_TOKEN"] = "review"
            publish()
            self.assertEqual(delete.call_count, 2)
            open_or_update("repo", "ready/fix", "sha", {})
        self.assertEqual(sent, [("pr comment", "review"), ("api", "personal")] * 2
                         + [("pr list", "personal"), ("pr comment", "personal")])


class IssueRequests(unittest.TestCase):
    title = "An unrelated resource is not restored"
    text = title + "\n\n## Problem\nThe resource stays depleted after the action ends."
    url = f"https://github.com/{UPSTREAM}/issues/700"
    marker = "<!-- openrune-review-followup:resource-not-restored -->"

    def run_issue(self, text=None, name="issue/resource-not-restored", responses=None):
        with patch("gate.git", return_value="a" * 40), patch("gate.tag_message", return_value=text), \
                patch("gate.gh", side_effect=responses or []) as gh, patch("gate.status") as status:
            issue("repo", name, "https://example.org/run")
            return gh, status

    def test_creates_only_an_unlabelled_upstream_issue(self):
        gh, status = self.run_issue(self.text, responses=["[[]]", json.dumps({"html_url": self.url})])
        args, kwargs = gh.call_args
        self.assertEqual(args, ("api", f"repos/{UPSTREAM}/issues", "--method", "POST", "--input", "-"))
        self.assertEqual(json.loads(kwargs["body"]), {"title": self.title, "body": self.text.split("\n\n", 1)[1] + "\n\n" + self.marker})
        self.assertEqual(status.call_args.args[2:], (True, f"published {self.url}", self.url))

    def test_reuses_open_closed_and_renamed_issues_across_pages(self):
        for state, title, body in [("open", self.title, None), ("closed", self.title, ""),
                                    ("closed", "Renamed by a maintainer", self.marker)]:
            with self.subTest(state=state, title=title):
                pages = [[{"title": self.title, "body": "", "html_url": "not-an-issue", "pull_request": {}}],
                         [{"title": title, "body": body, "state": state, "html_url": self.url}]]
                gh, status = self.run_issue(self.text, responses=[json.dumps(pages)])
                self.assertEqual(gh.call_count, 1)
                self.assertEqual(status.call_args.args[2:], (True, f"published {self.url}", self.url))

    def test_invalid_or_private_requests_never_publish(self):
        for text, name in [(None, "issue/resource"), ("", "issue/resource"), ("Title only", "issue/resource"),
                           ("\n\nBody only", "issue/resource"), ("x" * 257 + "\n\nBody", "issue/resource"),
                           (self.text, "issue/invalid/slug"), (self.text, "issue/openrune-custom"),
                           (self.text + "\n20261031T154017-df49f48@3581", "issue/resource"),
                           (self.text + "\nCloses #173", "issue/resource")]:
            with self.subTest(text=text, name=name):
                gh, status = self.run_issue(text, name)
                gh.assert_not_called()
                self.assertFalse(status.call_args.args[2])

    def test_issue_only_publish_creates_and_consumes_the_request(self):
        with tempfile.TemporaryDirectory() as root:
            upstream, fork = str(Path(root, "upstream")), str(Path(root, "fork"))
            def git(repo, *args):
                return subprocess.run(["git", "-C", repo, *args], env=ENV, check=True,
                                      capture_output=True, text=True).stdout.strip()
            Path(upstream).mkdir()
            git(upstream, "init", "-q", "-b", "main")
            Path(upstream, "README").write_text("Base")
            git(upstream, "add", "README")
            git(upstream, "commit", "-q", "-m", "Base")
            git(upstream, "clone", "-q", "--bare", upstream, fork)
            git(upstream, "tag", "-a", "--cleanup=verbatim", "issue/resource-not-restored", "-m", self.text)
            git(upstream, "push", "-q", fork, "refs/tags/issue/resource-not-restored")
            responses = ["[[]]", json.dumps({"html_url": self.url}), "{}"]
            env = {"RUN_URL": "https://example.org/run", "FORK_DEPLOY_KEY": "unused", "TAG": "", "SHA": ""}
            with patch.dict("os.environ", env), patch("gate.UPSTREAM_URL", upstream), \
                    patch("gate.FORK_URL", fork), patch("gate.PUSH_URL", fork), \
                    patch("gate.gh", side_effect=responses) as gh:
                publish()
            payload = json.loads(gh.call_args_list[1].kwargs["body"])
            self.assertEqual(payload["title"], self.title)
            self.assertIn(self.marker, payload["body"])
            self.assertEqual(git(fork, "tag", "--list", "issue/*"), "")
            self.assertEqual(git(fork, "rev-parse", "main"), git(upstream, "rev-parse", "main"))
            self.assertIn(f"description=published {self.url}", gh.call_args.args)

    def test_failed_lookup_does_not_create(self):
        failure = subprocess.CalledProcessError(1, ["gh"])
        gh, status = self.run_issue(self.text, responses=[failure])
        self.assertEqual(gh.call_count, 1)
        self.assertFalse(status.call_args.args[2])

    def test_failed_create_checks_for_success_without_reposting(self):
        failure = subprocess.CalledProcessError(1, ["gh"])
        for pages, success in [("[[]]", False),
                               (json.dumps([[{"title": self.title, "body": "", "html_url": self.url}]]), True)]:
            with self.subTest(success=success):
                gh, status = self.run_issue(self.text, responses=["[[]]", failure, pages])
                self.assertEqual(sum("--method" in call.args for call in gh.call_args_list), 1)
                self.assertEqual(status.call_args.args[2], success)


class FixedRequests(unittest.TestCase):
    sha = "b" * 40
    text = "`HitRules` now floors damage instead of rerolling it."
    issue_json = {"state": "open", "user": {"login": "eaglepurerocketgrape"},
                  "html_url": f"https://github.com/{UPSTREAM}/issues/449"}

    def run_fixed(self, text=None, name="fixed/449", issue=None, on_main=True):
        def git(repo, *args):
            if args[0] == "merge-base" and not on_main:
                raise subprocess.CalledProcessError(1, ["git"])
            return self.sha
        responses = [json.dumps(issue or self.issue_json), "{}", "{}"]
        with patch("gate.git", side_effect=git), patch("gate.tag_message", return_value=text), \
                patch("gate.gh", side_effect=responses) as gh, patch("gate.status") as status:
            fixed("repo", name, "https://example.org/run")
            return gh, status

    def test_comments_the_commit_and_closes_our_issue(self):
        gh, status = self.run_fixed(self.text)
        comment, close = gh.call_args_list[1:]
        self.assertEqual(comment.args[1], f"repos/{UPSTREAM}/issues/449/comments")
        self.assertEqual(json.loads(comment.kwargs["body"])["body"],
                         f"Fixed on main in https://github.com/{UPSTREAM}/commit/{self.sha}.\n\n{self.text}")
        self.assertIn("state=closed", close.args)
        self.assertEqual(status.call_args.args[2:], (True, f"closed {self.issue_json['html_url']}", self.issue_json["html_url"]))

    def test_never_touches_other_issues_or_unmerged_commits(self):
        for kwargs in [dict(issue={**self.issue_json, "user": {"login": "maintainer"}}),
                       dict(issue={**self.issue_json, "state": "closed"}),
                       dict(issue={**self.issue_json, "pull_request": {}}),
                       dict(on_main=False)]:
            with self.subTest(**{k: str(v) for k, v in kwargs.items()}):
                gh, status = self.run_fixed(self.text, **kwargs)
                self.assertLessEqual(gh.call_count, 1)
                self.assertFalse(status.call_args.args[2])

    def test_invalid_or_private_requests_never_post(self):
        for text, name in [(None, "fixed/449"), ("  ", "fixed/449"), (self.text, "fixed/abc"),
                           (self.text + " See #12.", "fixed/449"), (self.text + " 20261031T154017-df49f48@3581", "fixed/449")]:
            with self.subTest(text=text, name=name):
                gh, status = self.run_fixed(text, name)
                gh.assert_not_called()
                self.assertFalse(status.call_args.args[2])


class ReplacedPrs(unittest.TestCase):
    def test_only_upstream_urls_on_the_replaces_line(self):
        body = ("## Summary\n\nFixes https://github.com/OpenRune/OpenRune-Server/pull/5 elsewhere\n"
                "Replaces: https://github.com/OpenRune/OpenRune-Server/pull/527, "
                "https://github.com/OpenRune/OpenRune-Server/pull/529 https://github.com/Other/Repo/pull/1\n")
        self.assertEqual(replaced_prs(body), ["527", "529"])
        self.assertEqual(replaced_prs("no line https://github.com/OpenRune/OpenRune-Server/pull/5"), [])


if __name__ == "__main__":
    unittest.main()
