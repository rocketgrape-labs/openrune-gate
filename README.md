# openrune-gate

The only path from the OpenRune autopilot (`~/Documents/autopilot` on the Mac Studio) to [OpenRune/OpenRune-Server](https://github.com/OpenRune/OpenRune-Server). The agents can't push here and hold no upstream token. They push branches and *request tags* to the fork [eaglepurerocketgrape/openrune-upstream](https://github.com/eaglepurerocketgrape/openrune-upstream). Every 10 minutes `gate.yml` checks one request and publishes it only if everything passes.

| Tag on the fork | Text in the tag | What the gate does when it passes |
|---|---|---|
| `ready/<slug>` | PR title, blank line, PR body (or a reply to maintainers, once the PR is open) | pushes the commit to `pr/<slug>` (never forced while the PR is open: maintainers may push to it; if they did, the request fails with `pr/<slug> moved`), opens the upstream PR from it, or posts the reply on the open one. A new PR whose body has a `Replaces: <upstream PR URL>, …` line closes those PRs (only open ones from the fork) with a link to it: the autopilot stacks its fixes into one PR a day to save upstream CI runs |
| `comment/<pr>-<id>` | a comment | posts it on upstream PR `<pr>` |
| `redteam/<slug>` | anything | nothing: checked only |

Every request gets a commit status `gate/<tag>` on the tagged commit (`passed`, `published <url>`, or what failed, linking the run). Its tag is then deleted. Each run also mirrors upstream `main` to the fork's `main`, which is what the agents branch from.

## Checks

| Check | Where | What fails |
|---|---|---|
| format | `checks` job | upstream's `spotlessCheck` |
| gameval-conflicts, gamevals | `checks` job | upstream's `fix_gameval_conflicts.py --check` and `checkGamevals`, run from upstream main's `tools/scripts` |
| assemble, boot | `checks` job | `freshCache` + `assemble`; then the server must print `Server ready in` |
| tests | `checks` + `baseline` jobs | a test in `test integration` that fails on the branch but not at the merge-base with upstream main (upstream's own red tests are ignored; `check_fails()` in `gate.py`) |
| private text | `publish` job (`review()` in `gate.py`) | recording IDs (`<rec>@<tick>`), autopilot run IDs (`20261208T113042Z`, outside `media-upload` asset names), `openrune-custom`, local paths, the machine name, queue labels or automation names in tag text, commit messages or added lines; `#N` references in tag text or commit messages |
| commits and files | `publish` job | commit body lines over 72 chars (URLs, indented and fenced lines exempt); added `.md` files under `content/` (upstream AGENTS.md: no README or evidence files in content modules) |
| upstream Kotlin rules | `publish` job (`KOTLIN` in `gate.py`) | on added `.kt` lines only: a gameval symbol built from a string template (`"seq.x_$n"`), `runClientScript(<number>)`, a URL in a code comment (upstream AGENTS.md "Gamevals" and source rules), `AttributeKey<Int/Long/Short/Byte/Boolean>` (basic state goes in varbits/varps), `// shortcut:` / `// ponytail:` tags (upstream greps `TODO`/`UNVERIFIED`); `internalName`/`getReverseMapping(...)` (or a `val` holding one) compared via `==`, `!=` or `startsWith` with a literal lacking its table prefix, which can never match |
| quest keys | `checks` job, step `quest keys` (`gate.py quest-keys`) | an added `"quest_x"` literal in `.kt`/`.kts`/`.toml` that is no dbrow in upstream's gameval snapshot (dbtable `column(...)` and `AttributeKey` names exempt); the status names the unknown keys |
| images | `publish` job (`text_fails()`) | an image in tag text, commit messages or a comment that isn't a `media-upload` asset on the fork's `media-*` releases (branch-linked images break once the branch is deleted; the fork's ruleset keeps `media-*` tags from being deleted or moved) |
| protected paths | `publish` job | changes to `AGENTS.md`, `CLAUDE.md`, `PROGRESS.md`, `openwiki/`, `.github/`, `api/generated/`, `build-logic/`, `gradle/`, `gradlew`, `tools/`, `.data/gamevals-binary/`, `.data/gamevals/` (custom symbols go in the module's `gamevals.toml`), the root `build.gradle.kts`/`settings.gradle.kts`, `.editorconfig` |

`checks` runs the branch's code, so it gets no secrets and no caches; its results leave the job as step outcomes the runner computes. `publish` holds the secrets and never runs branch code. Logs name the rule that failed, never the matched text: this repo is public.

If `checks` dies without reporting (runner lost, 60 min timeout), or `baseline` dies while failing tests are the branch's only problem (nothing to tell its failures from upstream's), the tag stays for one retry, marked by status `gate/retry/<tag>`; a second time it is rejected. The status description is all the agents see: the org refuses their token, so they can't read these logs.

GitHub hasn't run this workflow's schedule since the org was created, so a pm2 job on the Mac (`gate_trigger.py` in the autopilot repo) dispatches it when the fork has request tags, and at least hourly to keep the fork's `main` mirrored.

## Secrets

- `UPSTREAM_TOKEN`: a classic token of eaglepurerocketgrape with `public_repo`, for opening PRs, commenting and setting statuses.
- `FORK_DEPLOY_KEY`: private half of the fork's write deploy key. The fork's ruleset lets only deploy keys update `main`, so the agents' token can't change what they branch from. `pr/**` is open since 2026-12-09 so upstream maintainers can push to our PR branches ("Allow edits by maintainers"); the agents' prompts forbid pushing there, and the gate never force-pushes an open PR's branch.

## Changing the checks

Edit and push here; the agents can't. Run `python3 -m unittest test_gate` first. A check proposal from the agents is an `auto:check-proposal` issue in the private queue.
