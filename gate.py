#!/usr/bin/env python3
"""The OpenRune autopilot's gate: the only thing that writes to OpenRune/OpenRune-Server.

Agents push request tags to the fork; this runs in GitHub Actions (gate.yml) and publishes what passes.
  pick              report pending comments and the first ready/ or redteam/ tag to GitHub Actions
  publish           mirror upstream main, post comment/, issue/ and fixed/ tags, publish or reject the picked tag
  review DIR TAG    print what review() finds in a local clone (for testing)
  failed-tests DIR  JSON list of the tests gradle recorded as failed under DIR
  failed-tasks DIR LOG  JSON list of the tasks LOG reports as failed, less test tasks DIR's JUnit XML explains
  dependency-outage LOG...  "true" when a LOG shows a repository refusing a download (HTTP 429 or 5xx) or a JVM memory fault, else empty
"""
import json
import os
import re
import subprocess
import sys
import tempfile

FORK = "eaglepurerocketgrape/openrune-upstream"
UPSTREAM = "OpenRune/OpenRune-Server"
FORK_URL = f"https://github.com/{FORK}.git"
UPSTREAM_URL = f"https://github.com/{UPSTREAM}.git"
PUSH_URL = f"git@github.com:{FORK}.git"

# Private names that must never reach upstream (osrs-rsps AGENTS.md, recording-ID rule).
PRIVATE = [
    (re.compile(r"\b\d{8}T\d{6}-[0-9a-f]{7}\b"), "recording id"),
    (re.compile(r"openrune-custom", re.I), "private queue repo name"),
    (re.compile(r"/Users/\w|/home/\w|~/Documents"), "local path"),
    (re.compile(r"macstudio|Macs-Mac-Studio", re.I), "machine name"),
    (re.compile(r"\bauto:(todo|claimed|review|changes|gating|approved|merged|blocked|large|digest|redteam|check-proposal|rule-proposal)\b"), "queue label"),
    (re.compile(r"autopilot-openrune-"), "automation name"),
]
# In prose (tag text, commit messages) a bare #N is a private queue number or closes the wrong upstream issue.
ISSUE_REF = (re.compile(r"(?<!rsprox\.net )(?<![\w/])#\d+\b"), "issue reference #N (link upstream PRs by URL)")
# Autopilot run ids also name private test records; media-upload's own asset names carry the same timestamp form.
RUN_ID = re.compile(r"\b\d{8}T\d{6}Z\b")
# Upstream-owned or build-defining files: a change here could weaken the very checks that judge it.
PROTECTED = re.compile(r"^(AGENTS\.md|CLAUDE\.md|PROGRESS\.md|openwiki/|\.github/|api/generated/|build-logic/|gradle/"
                       r"|gradlew|tools/|\.data/gamevals-binary/|\.data/gamevals/|build\.gradle\.kts$|settings\.gradle\.kts$|\.editorconfig$)")
# Upstream AGENTS.md rules a pattern can decide, on added Kotlin lines only (old code never blocks a change).
GAMEVAL_TABLES = ("obj|npc|loc|seq|spotanim|component|interface|inv|enum|struct|param|dbrow|dbtable|varbit|varp|varcon|varn"
                  "|varobj|clientscript|synth|jingle|midi|stat|mesanim|category|headbar|hitmark|area|bas|controller|currency"
                  "|font|models|projanim|queue|stalk|timer|walktrigger")
KOTLIN = [
    (re.compile(rf'"(?:{GAMEVAL_TABLES})\.[^"\n]*\$'), "gameval symbol built from a template (list every full symbol)"),
    (re.compile(r"\brunClientScript\(\s*\d"), "runClientScript with a numeric id (use a clientscript gameval)"),
    (re.compile(r"\bAttributeKey<\s*(?:Int|Long|Short|Byte|Boolean)\??\s*>"), "primitive AttributeKey (basic state goes in varbits/varps)"),
    (re.compile(r"//\s*(?:shortcut|ponytail):", re.I), "shortcut:/ponytail: comment (use TODO: or UNVERIFIED:)"),
]
CONST_VAL = re.compile(r"\bconst\s+val\s+(\w+)")
CONST_FAIL = "const val not in SCREAMING_SNAKE_CASE"
# Upstream AGENTS.md "Naming" documents this file as a lowercase legacy holder inherited from RSMod.
CONST_LEGACY = ":(exclude)api/config/*/Constants.kt"


def lowercase_consts(kotlin):
    """`const val` names that are not uppercase letters, digits and underscores starting with a letter.

    >>> lowercase_consts("const val Started = 1\\nprivate const val MAX_HITS = 3\\ninternal const val bad_2 = 2")
    ['Started', 'bad_2']
    >>> lowercase_consts("private const val MAX_HITS = 3\\nconst val X2 = 1\\nval started = 1")
    []
    """
    return [n for n in CONST_VAL.findall(kotlin) if not re.fullmatch(r"[A-Z][A-Z0-9_]*", n)]


QUEST_KEY = re.compile(r'"(quest_[a-z0-9_]+)"')
SYMBOL_ALIAS = re.compile(r"\bva[lr]\s+(\w+)\s*(?::\s*String\??\s*)?=\s*[^\n]*(?:\binternalName|getReverseMapping\([^)\n]*\))\s*$", re.M)
# New gameplay lookup tables belong in cache enums/dbtables (AGENTS.md); tests and tools live outside src/main/resources.
NEW_TSV = re.compile(r"^content/.+/src/main/resources/.+\.tsv$", re.I)
NEW_TSV_FAIL = "new TSV gameplay table in a content module (use cache pack enums or dbtables)"
CS2_FAIL = "CS2 client script added or modified (client scripts belong in OpenRune/OpenRune-FileStore)"
RSCM_REVERSE_FAIL = "direct RSCM.getReverseMapping call in content (first lookup scans the table; use typed APIs or the definition's gameval)"
CONTENT_MAIN_KT = ("--", "content/*.kt", ":(exclude)content/*/src/test/*")
# The packer keeps only the last server [[item]] overlay per id; these are the files it reads.
ITEM_FILE = re.compile(r"^(?:\.data/raw-cache/server/items\.toml|content/.+/pack/src/main/resources/pack/.+\.toml)$")
ITEM_BLOCK = re.compile(r"^\[\[item\]\][ \t]*\n(.*?)(?=^\[|\Z)", re.M | re.S)
ITEM_ID = re.compile(r'^id\s*=\s*"([^"\n]+)"', re.M)
UNPREFIXED_COMPARE = "internalName compared with an unprefixed symbol (always obj./npc./...; use isType)"


def unprefixed_symbol_compare(kotlin):
    """internalName / getReverseMapping values, or vals holding them, compared via ==, != or startsWith with a literal
    lacking a table prefix: names are always `obj.x`, so this never matches.

    >>> unprefixed_symbol_compare('val name = type.internalName\\nreturn name.startsWith("raw_")')
    True
    >>> unprefixed_symbol_compare('fun isRunePouch(internalName: String) = internalName.startsWith("rune_pouch")')
    True
    >>> unprefixed_symbol_compare('val n = RSCM.getReverseMapping(RSCMType.OBJ, id)\\nif (n == "nzone_black_mask") x()')
    True
    >>> unprefixed_symbol_compare('val name = type.internalName\\nname.endsWith("_i") || name == "obj.coins"')
    False
    """
    subjects = [r"\binternalName", r"getReverseMapping\([^)\n]*\)"] + [rf"\b{re.escape(n)}" for n in SYMBOL_ALIAS.findall(kotlin)]
    return bool(re.search(rf'(?:{"|".join(subjects)})\s*(?:[!=]=|\.startsWith\()\s*"(?!(?:{GAMEVAL_TABLES})\.)', kotlin))


# Strings first so a URL inside "…" is never read as a comment; then line and block comments.
KOTLIN_TOKENS = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*[\s\S]*?(?:\*/|$)')
COMMENT_URL = "URL in a code comment (sources go in the commit and PR text)"
IMAGE_URL = re.compile(r'!\[[^\]]*\]\(\s*<?([^)\s>]+)|<img\b[^>]*?\bsrc\s*=\s*["\']?([^"\'\s>]+)', re.I)
# Release assets outlive branches (a branch-based image link 404s once the branch is deleted); media-* tags are protected.
MEDIA_URL = re.compile(rf"https://github\.com/{re.escape(FORK)}/releases/download/media-[a-z0-9-]+/[a-z0-9-]+-\d{{8}}T\d{{6}}Z\.png")


# The builder form `onCommand(name) { … }`; the commands module's `onCommand(name, desc, ::fn)` helper already sets ADMINISTRATOR.
CHEAT = re.compile(r"\bonCommand\(\s*[^,()]+?\s*\)\s*\{")
RIGHTS_SET = re.compile(r"\brequiredRights\s*=\s*(?!null\b)\w")
CHEAT_RIGHTS = "cheat command without requiredRights (any player could run it)"


def cheats_without_rights(kotlin):
    """1-based lines of `onCommand(name) {` blocks that never set requiredRights (its default, null, lets anyone run it).

    >>> cheats_without_rights('onCommand("star") {\\n    desc = "x"\\n    cheat { spawn() }\\n}\\nonCommand("ok") {\\n    requiredRights = Rights.ADMINISTRATOR\\n    cheat {}\\n}\\nonCommand("tele", "Teleport", ::tele) {\\n    invalidArgs = "y"\\n}')
    {1}

    Only code counts: a mention in a comment or string, a null assignment or a `{` inside a string (stretching the block over later code) never satisfies it.
    >>> sorted(cheats_without_rights('onCommand("a") {\\n    // requiredRights = Rights.ADMINISTRATOR later\\n    desc = "requiredRights = Rights.X"\\n}\\nonCommand("b") {\\n    requiredRights = null\\n}\\nonCommand("c") {\\n    desc = "{"\\n    cheat {}\\n}\\nrequiredRights = Rights.ADMINISTRATOR\\nonCommand("d") {\\n    this.requiredRights = Rights.ADMINISTRATOR\\n}'))
    [1, 5, 8]
    """
    kotlin = KOTLIN_TOKENS.sub(lambda t: re.sub(r"[^\n]", " ", t.group()), kotlin)  # blank strings and comments, keep lines
    out = set()
    for m in CHEAT.finditer(kotlin):
        depth, end = 0, len(kotlin)
        for end in range(m.end() - 1, len(kotlin)):
            depth += {"{": 1, "}": -1}.get(kotlin[end], 0)
            if not depth:
                break
        if not RIGHTS_SET.search(kotlin[m.end():end]):
            out.add(kotlin.count("\n", 0, m.start()) + 1)
    return out


def comment_url_lines(text):
    """1-based lines of a Kotlin file where a comment (trailing, block or KDoc) holds a URL."""
    return {text.count("\n", 0, m.start() + u.start()) + 1
            for m in KOTLIN_TOKENS.finditer(text) if m.group().startswith("/")
            for u in re.finditer(r"https?://", m.group())}


def long_body_lines(messages):
    """Commit body lines over 72 chars, except URLs, indented/fenced blocks and valid co-author trailers.
    messages: `git log --format=%B%x00` output.

    >>> long_body_lines("Fix\\n\\n" + "x" * 73 + "\\n    " + "y" * 80 + "\\nsee https://" + "z" * 80 + "\\n\\0")
    1
    >>> long_body_lines("Fix " + "s" * 80 + "\\n\\n```\\n" + "c" * 80 + "\\n```\\n" + "w" * 72 + "\\n\\0")
    0
    >>> trailer = "Co-authored-by: Alex Perrin <44126061+AlexPerrin@users.noreply.github.com>"
    >>> len(trailer), long_body_lines("Fix\\n\\n" + trailer + "\\n\\0")
    (74, 0)
    >>> long_body_lines("Fix\\n\\n" + trailer.swapcase() + "\\n\\0")
    0
    >>> malformed = [trailer.replace("<", ""), trailer.replace("@", " "), trailer.replace("@", "@@"),
    ...              trailer.replace("Alex Perrin", " " * 11), trailer + " extra"]
    >>> [long_body_lines("Fix\\n\\n" + line + "\\n\\0") for line in malformed]
    [1, 1, 1, 1, 1]
    """
    n = 0
    for msg in messages.split("\0"):
        fenced = False
        for line in msg.strip("\n").split("\n")[2:]:
            if line.startswith("```"):
                fenced = not fenced
            elif not fenced and len(line) > 72 and not line.startswith(("    ", "\t")) and "://" not in line:
                if not re.fullmatch(r"Co-authored-by: [^\s<>][^<>]* <[^\s<>@]+@[^\s<>@]+>", line, re.I):
                    n += 1
    return n


def dbrow_names(path):
    """dbrow names in a gamevals.dat snapshot: u32 tables, each u16-length name, u32 count, u16-length `name=id` entries."""
    import struct
    d, p, names = open(path, "rb").read(), 4, set()
    for _ in range(struct.unpack_from(">I", d)[0]):
        (n,) = struct.unpack_from(">H", d, p)
        table = d[p + 2:p + 2 + n].decode()
        p += 2 + n
        (count,) = struct.unpack_from(">I", d, p)
        p += 4
        for _ in range(count):
            (n,) = struct.unpack_from(">H", d, p)
            if table == "dbrow":
                names.add(d[p + 2:p + 2 + n].decode().split("=", 1)[0])
            p += 2 + n
    return names


def bad_quest_keys(added, dbrows):
    """Quest keys (`"quest_x"`, the dbrow name QuestRequirements and drop tables take) that are no dbrow: they never match.
    dbtable column and AttributeKey names share the prefix and are skipped.

    >>> bad_quest_keys('hasCompleted("quest_observatoryquest")\\nquest = "quest_observatory"\\ncolumn("quest_req", X)\\nAttributeKey<Int>("quest_x")', {"quest_observatory"})
    ['quest_observatoryquest']
    """
    return sorted({k for line in added.splitlines() if "column(" not in line and "AttributeKey" not in line
                   for k in QUEST_KEY.findall(line) if k not in dbrows})


WIKI_URL = re.compile(r"https?://oldschool\.runescape\.wiki/[^\s)>\]\"'`<]+")
CACHE_PATH = re.compile(r"\.toml$|^\.data/|\.md$")
PACK_TOML = re.compile(r"(^|/)gamevals\.toml$|/pack/src/main/resources/pack/.+\.toml$")
CACHE_BOX = re.compile(r"^\s*[-*]\s*\[[xX]\]\s*Cache / gamevals / pack data", re.M)
WIKI_FAIL = "PR Summary cites a wiki source that no commit body cites (sources go in the commit messages)"
CACHE_BOX_FAIL = "pack or gamevals TOML changed but the Cache / gamevals / pack data box is not checked"


def section(text, name):
    """Body of the `## name` heading in a PR draft, or None."""
    m = re.search(rf"^##[ \t]+{name}[ \t]*$\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m and m[1]


def wiki_urls(text):
    """>>> sorted(wiki_urls("a https://oldschool.runescape.wiki/w/Cow#Drops, https://oldschool.runescape.wiki/w/Cow/."))
    ['https://oldschool.runescape.wiki/w/Cow']
    """
    return {u.split("#")[0].rstrip("/.,;:") for u in WIKI_URL.findall(text)}


def duplicate_items(repo, rev):
    """{item id: paths defining it} for ids with more than one server [[item]] overlay at `rev`."""
    defs = {}
    for p in git(repo, "ls-tree", "-r", "--name-only", rev).splitlines():
        if ITEM_FILE.match(p):
            for block in ITEM_BLOCK.findall(git(repo, "show", f"{rev}:{p}")):
                if m := ITEM_ID.search(block):
                    defs.setdefault(m[1], []).append(p)
    return {i: ps for i, ps in defs.items() if len(ps) > 1}


def reverse_lookup_added(text, added):
    """New direct RSCM.getReverseMapping calls (also bare or aliased when the file imports it).

    >>> reverse_lookup_added("import a.RSCM.getReverseMapping as rev\\n", "val n = rev(RSCMType.OBJ, id)")
    True
    >>> reverse_lookup_added("", "val n = getReverseMapping(t, id)")
    False
    >>> reverse_lookup_added("import dev.openrune.rscm.RSCM as Rscm\\n", "x = Rscm.getReverseMapping(t, id)")
    True
    >>> reverse_lookup_added("", "with(RSCM) { getReverseMapping(t, id) }")
    True
    >>> reverse_lookup_added("", "f(RSCM::getReverseMapping)")
    True
    >>> reverse_lookup_added("", "RSCM\\n    .getReverseMapping(t, id)")
    True
    >>> reverse_lookup_added("", "Rscm.getReverseMapping(t, id)")
    False
    >>> reverse_lookup_added("", "with(other) { getReverseMapping(t) }")
    False
    """
    recv = ["RSCM"] + re.findall(r"^import\s+[\w.]*\bRSCM\s+as\s+(\w+)\s*$", text, re.M)
    r = "(?<![\\w.])(?:" + "|".join(recv) + ")"
    names = [rf"{r}\s*\.\s*getReverseMapping\s*\(", rf"{r}\s*::\s*getReverseMapping\b",
             rf"\bwith\s*\(\s*{r}\s*\)\s*\{{[^}}]*?(?<![\w.])getReverseMapping\s*\("]  # shortcut: with-block scan stops at the first `}}`
    if m := re.search(r"^import\s+[\w.]*RSCM\.getReverseMapping(?:\s+as\s+(\w+))?\s*$", text, re.M):
        names.append(rf"(?<![\w.]){m[1] or 'getReverseMapping'}\s*\(")
    return any(re.search(n, added) for n in names)


def added_line_numbers(repo, base, sha, path):
    return {n for m in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", git(repo, "diff", "-U0", base, sha, "--", path), re.M)
            for n in range(int(m[1]), int(m[1]) + int(m[2] or 1))}


def git(repo, *args, env=None, keep_eol=False):
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=not keep_eol, env=env)
    if r.returncode:  # without this a failed push only shows "exit status 128" (2026-12-13: missing deploy key)
        print(f"git {args[0]} failed: {r.stderr.strip()[:300]}")
        r.check_returncode()
    return r.stdout.decode() if keep_eol else r.stdout


def added_text(repo, *diff_args):
    """Added lines of `git diff`, read via the new-line indicator: a line starting with `++` would print as `+++` and look like a file header (git >= 2.25)."""
    return "\n".join(l[1:] for l in git(repo, "diff", "--output-indicator-new=>", *diff_args).splitlines() if l.startswith(">"))


def text_fails(where, text, prose):
    rules = PRIVATE + ([ISSUE_REF] if prose else [])
    # Only the rule and the place: the log is public, the matched text may be what must stay private.
    fails = [f"{what} in {where}" for pat, what in rules if pat.search(text)]
    if RUN_ID.search(MEDIA_URL.sub("", text)):
        fails.append(f"autopilot run id in {where}")
    if prose and any(not MEDIA_URL.fullmatch(a or b) for a, b in IMAGE_URL.findall(text)):
        fails.append(f"image not uploaded with media-upload (fork release media-*) in {where}")
    return fails


def tag_message(repo, tag):
    kind, msg = git(repo, "for-each-ref", f"refs/tags/{tag}", "--format=%(objecttype)%00%(contents)").split("\0", 1)
    return msg if kind == "tag" else None


def review(repo, tag):
    """What blocks publishing the tagged commit: private text and protected paths, against upstream main."""
    msg = tag_message(repo, tag)
    if msg is None:
        return ["tag is not annotated (no text)"]
    sha = git(repo, "rev-parse", f"refs/tags/{tag}^{{commit}}").strip()
    base = git(repo, "merge-base", sha, "origin/main").strip()
    added = added_text(repo, base, sha)
    added_kt = added_text(repo, base, sha, "--", "*.kt")
    messages = git(repo, "log", "--format=%B%x00", f"{base}..{sha}")
    fails = text_fails("tag text", msg, True) + text_fails("commit messages", messages, True) \
        + text_fails("added lines", added, False) + [f"{what} in added Kotlin" for pat, what in KOTLIN if pat.search(added_kt)]
    if lowercase_consts(added_text(repo, base, sha, "--", "*.kt", CONST_LEGACY)):
        fails.append(f"{CONST_FAIL} in added Kotlin")
    if long := long_body_lines(messages):
        fails.append(f"{long} commit body line(s) over 72 chars")
    # --no-renames: a move lists both paths, so moving a file out of a protected path or into content/ can't hide as an R.
    if md := git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=A", base, sha, "--", "content/*.md").split():
        fails.append("Markdown file in a content module: " + ", ".join(md[:3]))
    # Upstream's protected root .editorconfig requires LF for all Kotlin sources and scripts.
    kt = []
    crlf = False
    for p in git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=AM", base, sha, "--", "*.kt", "*.kts").splitlines():
        text = git(repo, "show", f"{sha}:{p}", keep_eol=True)
        lines = added_line_numbers(repo, base, sha, p)
        if not crlf and "\r\n" in text:
            # Git counts only LF, not the other separators that str.splitlines() recognizes.
            crlf = any(n in lines and end[0] == "\r\n" for n, end in enumerate(re.finditer(r"\r?\n", text), 1))
        if p.endswith(".kt"):
            kt.append((text.replace("\r\n", "\n"), lines))
    if crlf:
        fails.append("CRLF in added Kotlin (use LF)")
    if any(comment_url_lines(text) & lines for text, lines in kt):
        fails.append(f"{COMMENT_URL} in added Kotlin")
    # Only commands whose onCommand line is added: upstream's own unprotected cheats never block a change.
    if any(cheats_without_rights(text) & lines for text, lines in kt):
        fails.append(f"{CHEAT_RIGHTS} in added Kotlin")
    if unprefixed_symbol_compare(added_kt):
        fails.append(f"{UNPREFIXED_COMPARE} in added Kotlin")
    # Renames on: a moved legacy TSV is an R, not a new file.
    if tsv := [c[-1] for c in (l.split("\t") for l in git(repo, "diff", "--name-status", "-M", base, sha).splitlines())
               if c[0] == "A" and NEW_TSV.match(c[-1])]:
        fails.append(f"{NEW_TSV_FAIL}: " + ", ".join(tsv[:3]))
    if cs2 := git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=AM", base, sha, "--", "*.cs2").split():
        fails.append(f"{CS2_FAIL}: " + ", ".join(cs2[:3]))
    if any(reverse_lookup_added(git(repo, "show", f"{sha}:{p}"), added_text(repo, base, sha, "--", p))
           for p in git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=AM", base, sha, *CONTENT_MAIN_KT).splitlines()):
        fails.append(f"{RSCM_REVERSE_FAIL} in added Kotlin")
    # Reply requests carry no template sections, so these two checks skip them.
    changed = git(repo, "diff", "--name-only", "--no-renames", base, sha).splitlines()
    if (types := section(msg, "Type of change")) is not None and not CACHE_BOX.search(types) and any(PACK_TOML.search(p) for p in changed):
        fails.append(CACHE_BOX_FAIL)
    cited = wiki_urls(section(msg, "Summary") or "")
    if cited and not cited & wiki_urls(messages) and not all(CACHE_PATH.search(p) for p in changed):
        fails.append(WIKI_FAIL)
    # Scan the base tree only for ids the tagged commit duplicates (it is slow on a big tree).
    if dup := duplicate_items(repo, sha):
        known = duplicate_items(repo, base)
        new = {i: ps for i, ps in dup.items() if i not in known}
    else:
        new = {}
    if new:
        fails.append("duplicate item overlay (the packer keeps only the last): "
                     + "; ".join(f"{i} in {', '.join(ps)}" for i, ps in list(new.items())[:3]))
    bad = [p for p in git(repo, "diff", "--name-only", "--no-renames", base, sha).splitlines() if PROTECTED.match(p)]
    if bad:
        fails.append("protected paths: " + ", ".join(bad[:5]) + (" …" if len(bad) > 5 else ""))
    if base == sha:
        fails.append("no commits on top of upstream main")
    return fails


def quest_key_fails(repo, dat):
    """Unknown quest keys on the checked-out commit's added lines, for the checks job (it has the gameval snapshot)."""
    base = git(repo, "merge-base", "HEAD", "origin/main").strip()
    added = added_text(repo, base, "HEAD", "--", "*.kt", "*.kts", "*.toml")
    return bad_quest_keys(added, dbrow_names(dat))


def remote_tags(prefixes):
    """{tag name: commit sha} on the fork, annotated tags peeled."""
    out = {}
    for line in subprocess.run(["git", "ls-remote", "--tags", FORK_URL, *[f"refs/tags/{p}/*" for p in prefixes]],
                               capture_output=True, text=True, check=True).stdout.splitlines():
        sha, ref = line.split("\t")
        name = ref.removeprefix("refs/tags/")
        if name.endswith("^{}"):
            out[name[:-3]] = sha
        else:
            out.setdefault(name, sha)
    return out


def pick():
    tags = remote_tags(["ready", "redteam", "comment"])
    if any(t.startswith("comment/") for t in tags):
        print("comments=true")
        tags = {t: sha for t, sha in tags.items() if not t.startswith("comment/")}
    if tags:
        name = sorted(tags, key=lambda t: (not t.startswith("ready/"), t))[0]
        print(f"tag={name}\nsha={tags[name]}")


def gh(*args, body=None, env=None):
    r = subprocess.run(["gh", *args], input=body, capture_output=True, text=True, env=env)
    if r.returncode:
        print(f"gh {args[0]} {args[1]} failed: {r.stderr.strip()[:300]}")
        r.check_returncode()
    return r.stdout


def junit_failures(root):
    """(gradle task path, test id) per <failure> or <error> in the JUnit XML gradle wrote under root."""
    import glob
    import xml.etree.ElementTree as ET
    for f in glob.glob(os.path.join(root, "**/build/test-results/**/*.xml"), recursive=True):
        # <module dir>/build/test-results/<task>/x.xml; settings.gradle.kts names a module dir `pack` `<parent>-pack`.
        head, _, rest = ("/" + os.path.relpath(f, root).replace(os.sep, "/")).partition("/build/test-results/")
        parts = head.strip("/").split("/") if head.strip("/") else []
        if len(parts) > 1 and parts[-1] == "pack":
            parts[-1] = f"{parts[-2]}-pack"
        task = ":" + ":".join(parts + [rest.split("/")[0]])
        for case in ET.parse(f).iter("testcase"):
            if case.find("failure") is not None or case.find("error") is not None:
                yield task, f"{case.get('classname')}.{case.get('name')}"


def failed_tests(root):
    """Test ids with a <failure> or <error> in the JUnit XML gradle wrote under root."""
    return sorted({test for _task, test in junit_failures(root)})


TASK_FAILED = re.compile(r"^> Task (:\S+) FAILED$|Execution failed for task '(:[^']+)'", re.M)


def failed_tasks(root, log):
    """Tasks the gradle log reports as failed, first first, except test tasks whose JUnit XML records a failure:
    check_fails() judges those by test id. What's left (a compile error, a test JVM that died) has no test id."""
    explained = {task for task, _test in junit_failures(root)}
    with open(log, errors="replace") as f:
        found = dict.fromkeys(a or b for a, b in TASK_FAILED.findall(f.read()))
    return [t for t in found if t not in explained]


# Branch code could print these errors too; that buys at most one retry. The JVM fault is a mapped file failing under
# the runner (stack-20261228: cache preload in AccountSaveCoherenceTest), not code: bad data throws BufferOverflowException.
OUTAGE = re.compile(
    r"Could not (?:GET|HEAD) '[^'\r\n]+'\.(?: Received status code (?:429|5\d\d) from server"
    r"|\r?\n[ \t]*> Read timed out[ \t]*\r?$)"
    r"|java\.lang\.InternalError: a fault occurred in an unsafe memory access operation", re.M)


def dependency_outage(*logs):
    """Whether a Gradle dependency download failed with a repository error or read timeout, or a JVM hit a memory fault."""
    for log in logs:
        if os.path.isfile(log):
            with open(log, errors="replace") as f:
                if OUTAGE.search(f.read()):
                    return True
    return False


def check_fails(outcomes, baseline, baseline_tasks=()):
    """Failed checks from the checks job's step outcomes. Tests fail only on failures that upstream main
    (baseline: its failed test ids, or None when the baseline job didn't finish) doesn't have too. A failed task
    without JUnit failures always fails; baseline_tasks only notes that upstream main fails it too."""
    outcomes = dict(outcomes)
    outage = outcomes.pop("dependency-outage", "")
    failed = json.loads(outcomes.pop("failed-tests", "") or "[]")
    tasks = json.loads(outcomes.pop("failed-tasks", "") or "[]")
    tests = outcomes.pop("tests", "skipped")
    fails = [f"{k} {v}" for k, v in sorted(outcomes.items()) if v != "success"]
    if tests == "skipped" and outcomes.get("assemble") == "success":
        fails.append("tests skipped")
    elif tests not in ("success", "skipped"):
        if tasks:
            fails.append(f"task {tasks[0]} failed without test results" + (f" (+{len(tasks) - 1})" if len(tasks) > 1 else "")
                         + ("; upstream main fails it too" if tasks[0] in baseline_tasks else ""))
        if not failed:
            if not tasks:
                fails.append("tests failure (no test results)")
        elif baseline is None:
            fails.append(NO_BASELINE)
        elif new := sorted(set(failed) - set(baseline)):
            fails.append("new failing tests: " + ", ".join(new[:3]) + (f" (+{len(new) - 3})" if len(new) > 3 else ""))
    return [OUTAGE_FAIL] + fails if outage and fails else fails


NO_BASELINE = "tests failure; no baseline to compare with"
OUTAGE_FAIL = "dependency download failed (HTTP 429/5xx or read timeout) or JVM memory fault, not a code failure"


def unfinished_job(outcomes, checks):
    """The job that died without a verdict, so one retry can give one: none of the checks job's outcomes, or
    failing tests as the only problem with no baseline to tell the branch's failures from upstream's.

    >>> unfinished_job({}, ["format missing"])
    'checks'
    >>> unfinished_job({"tests": "failure"}, [NO_BASELINE])
    'baseline'
    >>> unfinished_job({"tests": "failure", "format": "failure"}, ["format failure", NO_BASELINE])
    >>> unfinished_job({"tests": "success"}, [])
    >>> unfinished_job({"format": "failure"}, [OUTAGE_FAIL, "format failure"])
    'dependency downloads'
    """
    if not outcomes:
        return "checks"
    if OUTAGE_FAIL in checks:  # the checks' failures say nothing about the branch
        return "dependency downloads"
    return "baseline" if checks == [NO_BASELINE] else None


def status(sha, context, ok, description, url):
    gh("api", f"repos/{FORK}/statuses/{sha}", "-f", f"state={'success' if ok else 'failure'}", "-f", f"context=gate/{context}",
       "-f", f"description={description[:140]}", "-f", f"target_url={url}")


def publish():
    run_url, tag, sha = os.environ["RUN_URL"], os.environ.get("TAG", ""), os.environ.get("SHA", "")
    review_token = os.environ.pop("REVIEW_TOKEN", "")
    with tempfile.TemporaryDirectory() as tmp:
        key = os.path.join(tmp, "key")
        with open(key, "w") as f:
            f.write(os.environ["FORK_DEPLOY_KEY"].strip() + "\n")
        os.chmod(key, 0o600)
        env = {**os.environ, "GIT_SSH_COMMAND": f"ssh -i {key} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"}
        repo = os.path.join(tmp, "repo")
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", UPSTREAM_URL, repo], check=True)
        # The fork's main mirrors upstream so agents' branches (based on it) never carry workflow changes they can't push.
        git(repo, "push", "-q", "--force", PUSH_URL, "origin/main:refs/heads/main", env=env)
        git(repo, "fetch", "-q", FORK_URL, "+refs/tags/comment/*:refs/tags/comment/*", "+refs/tags/ready/*:refs/tags/ready/*",
            "+refs/tags/redteam/*:refs/tags/redteam/*", "+refs/tags/issue/*:refs/tags/issue/*",
            "+refs/tags/fixed/*:refs/tags/fixed/*")

        for name in git(repo, "tag", "--list", "comment/*").split():
            if not review_token:
                print("No review token. Leaving comment tags for the next run.")
                break
            comment(repo, name, run_url, review_token)
            delete_tag(repo, name, env)

        for name in git(repo, "tag", "--list", "issue/*").split()[:1]:
            issue(repo, name, run_url)
            delete_tag(repo, name, env)

        for name in git(repo, "tag", "--list", "fixed/*").split()[:1]:
            fixed(repo, name, run_url)
            delete_tag(repo, name, env)

        if tag:
            if tag not in git(repo, "tag", "--list", tag).split():
                print(f"{tag} was withdrawn since the checks ran")
                return
            if git(repo, "rev-parse", f"refs/tags/{tag}^{{commit}}").strip() != sha:
                print(f"{tag} moved since the checks ran; the next run checks it")
                return
            outcomes = json.loads(os.environ.get("CHECKS") or "{}")
            # A baseline whose downloads were refused has no trustworthy failure list: treat it as unfinished.
            base_ok = os.environ.get("BASELINE_RESULT") == "success" and not os.environ.get("BASELINE_OUTAGE")
            base = json.loads(os.environ.get("BASELINE_FAILED") or "null") if base_ok else None
            base_tasks = json.loads(os.environ.get("BASELINE_TASKS") or "[]") if base_ok else []
            fails = review(repo, tag)
            checks = check_fails(outcomes, base, base_tasks)
            # A job died (runner lost, 60 min timeout). Retry once; the marker has its own context so the reviewer
            # and precheck, which read gate/<tag> only, keep waiting.
            retried = any(s["context"] == f"gate/retry/{tag}" for s in json.loads(gh("api", f"repos/{FORK}/commits/{sha}/statuses")))
            if (job := unfinished_job(outcomes, checks)) and not fails and not retried:
                status(sha, f"retry/{tag}", False, f"{job} did not finish; retrying once", run_url)
                print(f"{tag} {sha[:9]}: {job} did not finish; left for one retry")
                return
            fails += checks
            if not outcomes:
                fails.append("checks did not finish" + (" twice (runner lost or 60 min timeout: memory or a hanging test?)" if retried else ""))
            elif os.environ.get("CHECKS_RESULT") != "success":
                fails.append(f"checks job {os.environ.get('CHECKS_RESULT') or 'missing'}")
            url = run_url
            if not fails and tag.startswith("ready/"):
                try:
                    url = open_or_update(repo, tag, sha, env)
                except subprocess.CalledProcessError as e:
                    fails.append(f"publish failed: {(e.stderr or '').strip()[:80]}")
            status(sha, tag, not fails, "; ".join(fails) or ("passed" if tag.startswith("redteam/") else f"published {url}"), url)
            delete_tag(repo, tag, env)
            print(f"{tag} {sha[:9]}: {'; '.join(fails) or 'passed'}")


def delete_tag(repo, name, env):
    # Only if the agent hasn't re-pushed it since the fetch.
    old = git(repo, "rev-parse", f"refs/tags/{name}").strip()
    git(repo, "push", "-q", f"--force-with-lease=refs/tags/{name}:{old}", PUSH_URL, f":refs/tags/{name}", env=env)


def comment(repo, name, run_url, review_token):
    """comment/<pr>-<anything>: post the tag text on upstream PR <pr>."""
    sha = git(repo, "rev-parse", f"refs/tags/{name}^{{commit}}").strip()
    m = re.fullmatch(r"comment/(\d+)-[\w.-]+", name)
    msg = tag_message(repo, name)
    fails = ["tag name must be comment/<pr>-<id>"] if not m else ["tag is not annotated (no text)"] if not msg or not msg.strip() else \
        text_fails("comment", msg, True)
    url = run_url
    if not fails:
        try:
            url = gh("pr", "comment", m.group(1), "-R", UPSTREAM, "--body-file", "-", body=msg,
                     env={**os.environ, "GH_TOKEN": review_token}).strip() or run_url
        except subprocess.CalledProcessError as e:
            fails.append(f"posting failed: {(e.stderr or '').strip()[:80]}")
    status(sha, name, not fails, "; ".join(fails) or f"posted {url}", url)
    print(f"{name}: {'; '.join(fails) or 'posted'}")


def existing_issue(title, marker):
    # Read the issue list, not the search index: a successful create can report an error before search catches up.
    pages = json.loads(gh("api", "--paginate", "--slurp", f"repos/{UPSTREAM}/issues?state=all&per_page=100"))
    return next((i["html_url"] for page in pages for i in page if "pull_request" not in i
                 and (i["title"].casefold() == title.casefold() or marker in (i.get("body") or ""))), None)


def issue(repo, name, run_url):
    """issue/<stable-slug>: open one public follow-up, or reuse an existing open or closed issue."""
    sha = git(repo, "rev-parse", f"refs/tags/{name}^{{commit}}").strip()
    msg = tag_message(repo, name)
    fails = ["tag name must be issue/<stable-slug>"] if not re.fullmatch(r"issue/[a-z0-9]+(?:-[a-z0-9]+)*", name) else []
    fails += text_fails("issue tag name", name, True)
    if not msg:
        fails.append("tag is not annotated (no text)")
    else:
        fails += text_fails("issue", msg, True)
    title, _, body = (msg or "").partition("\n\n")
    title, body = title.strip(), body.strip()
    if not title or "\n" in title or len(title) > 256 or not body:
        fails.append("issue needs a title (at most 256 characters), a blank line and a body")
    url = run_url
    if not fails:
        marker = f"<!-- openrune-review-followup:{name.removeprefix('issue/')} -->"
        try:
            url = existing_issue(title, marker)
            if not url:
                try:
                    url = json.loads(gh("api", f"repos/{UPSTREAM}/issues", "--method", "POST", "--input", "-",
                                        body=json.dumps({"title": title, "body": f"{body}\n\n{marker}"})))["html_url"]
                except subprocess.CalledProcessError:
                    url = existing_issue(title, marker)
                    if not url:
                        raise
        except subprocess.CalledProcessError:
            fails.append("issue lookup or creation failed; check upstream issues before resending")
    status(sha, name, not fails, "; ".join(fails) or f"published {url}", url or run_url)
    print(f"{name}: {'; '.join(fails) or 'published'}")


def fixed(repo, name, run_url):
    """fixed/<issue>: say on one of our open upstream issues that main fixed it at the tagged commit, then close it."""
    sha = git(repo, "rev-parse", f"refs/tags/{name}^{{commit}}").strip()
    m = re.fullmatch(r"fixed/(\d+)", name)
    msg = (tag_message(repo, name) or "").strip()
    fails = ["tag name must be fixed/<issue number>"] if not m else ["tag is not annotated (no text)"] if not msg else \
        text_fails("fixed", msg, True)
    if not fails:
        try:
            git(repo, "merge-base", "--is-ancestor", sha, "origin/main")
        except subprocess.CalledProcessError:
            fails.append("tagged commit is not on upstream main")
    url = run_url
    if not fails:
        try:
            i = json.loads(gh("api", f"repos/{UPSTREAM}/issues/{m[1]}"))
            # Only our own open issues: the gate never closes a maintainer's or another contributor's issue.
            if "pull_request" in i or i["state"] != "open" or i["user"]["login"] != FORK.split("/")[0]:
                fails.append("not an open issue opened by the fork's owner")
            else:
                text = f"Fixed on main in https://github.com/{UPSTREAM}/commit/{sha}.\n\n{msg}"
                gh("api", f"repos/{UPSTREAM}/issues/{m[1]}/comments", "--method", "POST", "--input", "-",
                   body=json.dumps({"body": text}))
                gh("api", f"repos/{UPSTREAM}/issues/{m[1]}", "--method", "PATCH", "-f", "state=closed",
                   "-f", "state_reason=completed")
                url = i["html_url"]
        except subprocess.CalledProcessError:
            fails.append("issue lookup, comment or close failed; check the issue before resending")
    status(sha, name, not fails, "; ".join(fails) or f"closed {url}", url)
    print(f"{name}: {'; '.join(fails) or 'closed'}")


def replaced_prs(body):
    """Upstream PR numbers on the body's `Replaces:` line (a stack that supersedes our single PRs)."""
    line = next((l for l in body.splitlines() if l.startswith("Replaces:")), "")
    return re.findall(rf"https://github\.com/{re.escape(UPSTREAM)}/pull/(\d+)", line)


def open_or_update(repo, tag, sha, env):
    """Point pr/<slug> at the commit; open the upstream PR from it, or post the tag body as a reply on the open one.
    A new PR closes the open PRs of ours its body's `Replaces:` line lists (they were stacked into it).
    An open PR's branch is never force-pushed: maintainers may push to it ("Allow edits by maintainers")."""
    slug = tag.removeprefix("ready/")
    owner = FORK.split("/")[0]
    head = f"{owner}:pr/{slug}"
    found = json.loads(gh("pr", "list", "-R", UPSTREAM, "--head", f"pr/{slug}", "--state", "open", "--json", "number,url,headRepositoryOwner"))
    found = [p for p in found if p["headRepositoryOwner"]["login"] == owner]
    try:
        git(repo, "push", "-q", *([] if found else ["--force"]), PUSH_URL, f"{sha}:refs/heads/pr/{slug}", env=env)
    except subprocess.CalledProcessError as e:
        raise subprocess.CalledProcessError(e.returncode, e.cmd, stderr=f"pr/{slug} moved (maintainer commits?): merge it in") from e
    title, _, body = tag_message(repo, tag).partition("\n")
    body = body.strip()
    if not found:
        url = gh("pr", "create", "-R", UPSTREAM, "--base", "main", "--head", head, "--title", title.strip(), "--body-file", "-", body=body).strip()
        for n in replaced_prs(body):
            try:
                old = json.loads(gh("pr", "view", n, "-R", UPSTREAM, "--json", "state,headRepositoryOwner"))
                if old["state"] == "OPEN" and old["headRepositoryOwner"]["login"] == owner:
                    gh("pr", "close", n, "-R", UPSTREAM, "--comment", f"Stacked into {url} to save CI runs.")
            except subprocess.CalledProcessError as e:  # the stack is published; a PR left open is closed by hand
                print(f"closing replaced PR {n} failed: {(e.stderr or '').strip()[:80]}")
        return url
    if body:
        gh("pr", "comment", str(found[0]["number"]), "-R", UPSTREAM, "--body-file", "-", body=body)
    return found[0]["url"]


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "pick":
        pick()
    elif cmd == "publish":
        publish()
    elif cmd == "review" and len(sys.argv) == 4:
        fails = review(sys.argv[2], sys.argv[3])
        print("\n".join(fails) or "passed")
        sys.exit(1 if fails else 0)
    elif cmd == "failed-tests" and len(sys.argv) == 3:
        print(json.dumps(failed_tests(sys.argv[2])))
    elif cmd == "failed-tasks" and len(sys.argv) == 4:
        print(json.dumps(failed_tasks(sys.argv[2], sys.argv[3])))
    elif cmd == "dependency-outage" and len(sys.argv) > 2:
        print("true" if dependency_outage(*sys.argv[2:]) else "")
    elif cmd == "quest-keys" and len(sys.argv) == 4:
        print(",".join(quest_key_fails(sys.argv[2], sys.argv[3])))
    else:
        sys.exit(__doc__)
