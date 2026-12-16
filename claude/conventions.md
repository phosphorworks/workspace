<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# phosphor-works conventions

These rules apply to every phosphor-works repository. Each repository's CLAUDE.md has two parts. The first is the
shared block that `workspace/tools/sync` writes from `workspace/sync/claude-header.md`: the title, where the rules
and tooling come from, and the import of this file. Change it there, never in a repository. The second is the
repository's own, under these sections in this order: `Overview`, `Layout` and `Build and test` (always), then
`Rules`, `Code`, `Skills and agents`, `Other repositories` and `Where things are` (when the repository has some).
A section adds only what this file does not say. When a repository rule and this file disagree, change one of them
so that they agree. `tools/sync --check` reports a block that drifted and a section that is missing, unknown or out
of order.

## The repositories

- Every repository is a sibling checkout under one folder. The `workspace` repository clones them with
  `vcs import --skip-existing --input workspace.repos ..`.
- Each repository builds and runs only its own tests, in its own build. An app never builds the tests of a library
  that it adds, and the `workspace` superbuild builds no tests.
- The `workspace` superbuild builds the libraries and the apps in one tree. Use it to change a library and an app
  together: `cmake --workflow --preset dev` builds everything, and `--preset plasmazones`, `lambent`, `afterglow` or
  `phosphor` builds one app against the sibling libraries. Each preset has an `-asan` twin.
- A change that spans repositories is a change set: one branch name in each repository that it touches.
  `workspace/tools/change` makes the branches, opens the pull requests and links them (`start`, `push`), and shows
  the set (`status`). `start` makes the branch in a worktree of each repository, `../.worktrees/<set>/<repo>`, and
  `path` says where each one is. Merge the
  libraries first. Then move the pins to the merged commit with `tools/change pin LIBRARY COMMIT`: it changes the
  VERSION, URL, FILE and SHA256 together in `cmake/<Project>Dependencies.cmake`, and the same archive in each Nix
  recipe. The recipes of the `packaging` repository hold no pin: its workflows write the pins of the tree that they
  build into them, so a pin move never changes them. `tools/change clean` removes the worktrees and branches of a merged set. A pin of a
  phosphor-works repository names its archive under `${PHOSPHOR_FORGE}`, never under the address itself.
  `tools/sync` writes the default address into each pin file from `"forge"` in `sync/repos.json`. When the
  repositories move, change it there. `-DPHOSPHOR_FORGE=<url>` fetches from another address that serves the same
  archives. `-DCPM_<library>_SOURCE=<dir>` builds an app against a local checkout before the pin moves.
  An app pins phosphor-libs at the commit that each library it builds pins, because the app's pin wins in the
  build. `workspace/tools/sync --check` reports two pins that differ, `tools/change push` does not push a
  repository that has them, and the Pins job of the shared CI fails a pull request that has them.
- Each library repository has its own version, in `project()` of its `CMakeLists.txt` and in a `vX.Y.Z` tag, after
  [Semantic Versioning](https://semver.org/spec/v2.0.0.html). While the major version is 0, a change that breaks the
  API or the ABI increases the minor version, and any other release increases the patch version. Each library
  repository records its releases in `CHANGELOG.md`: a pull request that changes what the library does adds a line
  under `Unreleased`. To release, move `Unreleased` to the new version, set `project()` to it, and tag that commit
  on `main`, or on the release branch for a patch release. The `packaging` repository packages each tag. The apps
  still pin a commit, normally a tagged one.
- Each repository with numbered releases has a release branch `vX.Y` for each minor release that ships, cut at its
  tag `vX.Y.0`. A patch release `vX.Y.Z` comes from that branch, because `main` can already hold changes that break
  the API. Merge a fix to `main` first. Then cherry-pick it to `vX.Y` in a pull request from a branch of its own,
  because a merge deletes the head branch of its pull request. Tag the patch release on `vX.Y`. A release branch
  takes changes through pull requests only, as `main` does. The CI of each repository runs on pushes to `main` and
  to each branch that matches `v[0-9]+.[0-9]+`.
- A library repository names no app: not in code, tests, CMake, documents or comments. What is specific to an app
  is a parameter or a registration that the app supplies. `tools/check-app-names.py`, which `workspace/tools/sync`
  writes, fails the CI of each library repository on an app name. The release history of `CHANGELOG.md` is the only
  exception.
- When the superbuild or the shared tooling finds a problem in one repository, fix it in that repository. Do not add
  a workaround to `workspace`.
- The Claude skills, agents and guard come from the plugins in `workspace/plugins/`. Change them in the `workspace`
  checkout, not in the installed copy under `~/.claude/plugins/`.
- Traps that cost a session are lessons in `workspace/plugins/phosphor-works/lessons/`, not bullets in a CLAUDE.md.
  A prompt hook shows the ones that fit. Record a new one with `phosphor-works:record-lesson`.

## How to work

- Do what was asked, and nothing more. Ask only about real decisions. When the next step is clear, do it.
- Solve the root cause. Do not add workarounds, TODOs or temporary fixes.
- Read a file before you edit it. Put temporary files in the session scratchpad, never in a repository.
- Trust what the user says they did (installed, restarted, tested). Do not question it.
- Never use `sudo`, and never install into the system. To check an install layout, install into a directory under
  `/tmp` (`DESTDIR` or `--prefix`). When a task needs a system package, tell the user which one and why.
- Never touch the user's running desktop or apps: no D-Bus calls to their session, no restarts, no `pkill` or
  `killall`. Test against a nested session with its own bus and display. To stop a process that you started, list
  it with `pgrep -a NAME` and run `kill PID`, never `kill $(pgrep -f ...)`.
- Never commit a secret, a credential or an `.env` file, and never put a token in a command line or a log line.
- The Bash tool runs zsh. Quote a glob that can match nothing (`'*.md'`), and do not start a word with `=`
  (`echo ====` fails).
- Run each build, test run and measurement through `workspace/tools/run-slot <command>`. It waits for one of the 2
  build slots of the machine, and runs the command in a systemd scope with `MemoryMax=20G` and no swap. Without the
  cap, systemd-oomd can stop the user's session. The slot is free again when the command ends. A measurement runs
  with `run-slot --exclusive <command>`, which takes both slots for its whole phase. `run-slot --status` shows who
  holds each slot and who waits. Set `RUN_SLOT_HOLDER` in the environment of a session to name its runs there.
- Use `-j12` for a Debug build and for `ctest`, and `-j10` for a `relwithdebinfo` build or a whole Afterglow build
  with its tests. The presets build with 6 jobs and test with 3. Memory limits the job count, not the number of
  CPUs, because some test files need about 2.5 GB each to compile.
- A change is finished when it builds with no warnings and its tests pass. A green suite is not proof that a change
  in behavior works: verify it live where the repository's verify skill says so.
- Review a code change before you open its pull request. Run the reviewer agents that own the changed files, in
  parallel: the app plugin's `<app>:*-reviewer` agents first, else the shared `phosphor-works:*-reviewer` for that
  domain. Give each one the diff and the goal, not your conclusions, and have it review the diff only. Fix each real
  finding, with a test when it is a bug, and run the reviewers again on what changed until they find nothing real.
  The pull request body lists each finding and what you did about it. A brief that gives code work to an agent
  includes this step. `phosphor-works:code-audit` reads whole files and runs only when someone asks for it.
- The shared git hooks run clang-format and qmlformat on the staged files and check the commit message.
  `lefthook install` sets them up in a checkout, and `workspace/tools/setup` runs it in every repository.
- `.clang-format`, `.editorconfig`, `CMakePresets.json`, `CONTRIBUTING.md` and the shared git hooks come from
  `workspace/tools/sync` and `workspace/lefthook/common.yml`. Never change them in a repository: change them in
  `workspace` and run `tools/sync`. Every C++ repository has the presets `dev` (Debug, `build/`), `release`,
  `relwithdebinfo` and `asan`.
- The C++ CI comes from `workspace/.github/workflows/cpp-ci.yml`. The `ci.yml` of each C++ repository calls it with what
  differs (the pin file, the preset, the Nix package check). Change the shared jobs in `cpp-ci.yml`, not in a
  repository. PlasmaZones' `ci.yml` also has jobs of its own. A warning fails the build, the lint checks every tracked
  C++ and QML file, and the Pins job checks that each pin agrees with the pins of the libraries. Every repository uses
  the shared CI and hooks at one tag of `workspace`, which `tools/sync` writes. A change to them reaches the
  repositories with a new tag and a change set.
- Example programs live in `examples/` at the repository root, never inside a library or app directory. They are
  built only with an option that is off by default (`PHOSPHOR_LIBS_BUILD_EXAMPLES`,
  `PHOSPHOR_SHELL_LIBS_BUILD_EXAMPLES`), so CI and the apps never build them. A test that needs an example builds it
  as its own fixture or reads it as data, so the example cannot fall behind.
- Every session works in worktrees of its own: `workspace/tools/change start NAME REPO...` makes them, also for a
  change in one repository. The main checkouts (`../<repo>`) are shared by every session and stay on `main`, up to
  date through `workspace/tools/setup`. The command guard refuses a commit, a branch switch or an edit there. Run
  the superbuild of a set from its workspace worktree, or with `-DWORKSPACE_CHANGE_SET=<set>`.
- Work on a branch. Never push to `main`. Stage files by name, never with `git add -A` or `git add .`.
- Land work through a pull request, and merge your own pull request when every check passes. A flaky check gets a
  root-cause fix, not a re-run. Every repository merges by rebase only, so each commit of a pull request lands on
  `main` as it is and the history has no merge commits. Make each commit a complete Conventional Commit. When a
  branch conflicts with `main`, rebase it onto `origin/main` and push it with `git push --force-with-lease origin
  BRANCH`. Never merge `main` into a branch, and never force-push `main`. Wait for checks and merge with
  `workspace/tools/pr-wait` (`phosphor-works:pr-wait`), never with a polling loop of your own. Leave pull requests that you did not open alone: the user's, other
  sessions' and contributors'.

## Stacked pull requests

A stack is a set of pull requests in one repository with chained bases. The base of each one is the branch of the
one below it. Use `gh stack`, the GitHub extension for stacks
([docs](https://docs.github.com/en/pull-requests/how-tos/stacked-pull-requests)). Install it with
`gh extension install github/gh-stack`.

- All branches of a stack must be in the same repository. A branch in a fork cannot be in a stack.
- To link the pull requests, run `GH_REPO=OWNER/REPO gh stack link A B C`, with the numbers from the bottom to the
  top. With numbers, it pushes nothing. Use `GH_REPO`, because the `--repo` flag does not work.
- `gh api repos/OWNER/REPO/stacks/N` shows a stack.
- A pull request in a stack cannot change its base. To change it, run `gh stack unstack N`, then
  `gh pr edit N --base BRANCH`, then link the stack again.
- When the bottom pull request merges, GitHub rebases the others on its server. Then it sets the base of the next
  one to `main`.
- Merge from the bottom up only. A pull request that merges before the one below it lands in that branch, not in
  `main`.

## Issues

Planned work across the suite is an issue in the `workspace` repository, with these labels:

| Label | When |
| --- | --- |
| Type: `bug`, `enhancement`, `documentation` or `decision` | Always one. `decision` is a choice that must be made before the work can start. |
| `repo: NAME` | One for each repository that the work changes. |
| `area: ci`, `area: packaging`, `area: testing`, `area: performance` | When the work belongs to one of these themes. |
| A milestone (`Packaging phase 0`, `PlasmaZones 4.0 (Facet)`, `Phosphor compositor`, `Settings redesign`) | When the work is part of that plan. |

- In the browser, open an issue from a form. The form asks for the repositories and areas, and
  `.github/workflows/issue-labels.yml` turns the answers into labels.
- With gh, pass the labels: `gh issue create -R phosphorworks/workspace --label "repo: NAME" --label enhancement`.
  The command guard blocks a workspace issue with no `repo:` label or no type label.
- An issue that still has no `repo:` label or no type label gets `needs-triage`, until someone adds them.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) in every repository.

- Subject: `<type>(<scope>): <description>`. The scope is optional. Add `!` after the type or scope for a breaking
  change.
- Types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`.
- Write the description in the imperative mood, in lowercase, with no full stop at the end.
- In the body, say what changed, why, and how you verified it. Check each claim against the staged diff.
- Merge and revert commits keep the subject that git gives them.

## Writing

Write all text in controlled English, after the principles of
[ASD-STE100, Issue 9](https://www.asd-ste100.org/assets/files/ASD-STE100_ISSUE9.pdf). These rules do not claim full
compliance with the standard's dictionary.

All text means every text in a repository and around it:

- User-facing text: UI strings, setting descriptions, pack and data metadata, `.desktop` files, AppStream metadata,
  package descriptions, CHANGELOG entries and documentation.
- Developer text: READMEs, `docs/`, CLAUDE.md files, code comments and log messages.
- The Claude Code plugins: skills, agents, review notes and lessons.
- Commit messages and pull request descriptions.

Text that is not ours keeps its words: code, commands, paths and identifiers, quotations, and the names and messages
of other projects. A machine check covers user-facing text where a repository has one. Review covers the rest.
Every README and `docs/` page follows these rules and the standard shape in "Documents". When a change edits other
text that breaks a rule, correct it in the same change.

Sentences and procedures:

- Use active voice and present tense where possible.
- Give each term one meaning, and use the same term for the same item.
- Use American spelling.
- Keep a procedural sentence to 20 words or fewer, and a descriptive sentence to 25 words or fewer.
- Give one instruction in each numbered step.
- State the condition before the instruction when the condition affects the action.
- Separate actions from their expected results.
- Use tables for fields, choices, limits and comparisons.
- State limits with units, and say what happens at the limit.
- Keep code, commands, paths, option names and API identifiers exactly as they are.

Punctuation and style:

- Do not join clauses with an em dash or a semicolon. Do not use a spaced hyphen as a dash.
- Do not use a colon for effect ("Label: payload"). Real field labels are correct.
- Do not use rule-of-three lists or "not just X, but Y" for effect.

Technical terms can stay when ordinary words would lose precision (for example Luau, QRhi, Wayland, layer-shell,
shader, pane). Explain a new term at its first use when the reader needs it.

## Documents

Every README and every page in `docs/` has one of the shapes below. `tools/sync --check` reports a page whose `##`
sections are missing, unknown or out of order.

Each page starts with the two SPDX lines as HTML comments, then the `#` title, then one paragraph with no heading.
For a README, the paragraph says what the product or library is for. For a `docs/` page, it says what the page tells
and who reads it. Headings use sentence case. A `##` heading names a subject ("Sockets") or, for a procedure, an
action ("Install a pack").

| Page | Sections, in this order (optional ones in brackets) |
| --- | --- |
| App README (an app repository's `README.md`) | `Features`, `Install`, `Build`, [`Documentation`], `Contributing`, `License` |
| Collection README (a library repository's `README.md`) | `Libraries`, `Build`, `Use from an app`, `Contributing`, `License` |
| Library README (`libs/<library>/README.md`) | `Responsibility`, `Key types`, `Use`, [topic sections], [`Design notes`], `Dependencies`, [`See also`] |
| Other README (any other `README.md`: a repository of data or tools, an example, a tool directory) | [`Contents`], [`Use`], [topic sections], [`Contributing`], [`License`] |
| Documentation index (`docs/README.md`) | `Pages` |
| `docs/` page (every other page in `docs/`) | topic sections, [`Limits`], [`Troubleshooting`], [`See also`] |

- A README holds the purpose, the main features, the shortest build and install steps, and links. Procedures, API
  details, limits and examples go in `docs/`.
- `Libraries` and `Pages` are tables with one row for each library or page and a one-sentence description.
- `Contributing` links to the repository's `CONTRIBUTING.md`. `License` names the license and says where the texts
  are.
- Link to a page of the same repository with a relative path, and to another repository with its full GitHub URL.
- A page tells how the product is now. Do not put plans, audits, status reports, session summaries, dates of work
  or TODO lists in a repository. Planned work is an issue in the `workspace` repository.

## Licenses

- Every file that can hold a comment starts with `SPDX-FileCopyrightText: 2026 Phosphor Works Team` and an
  `SPDX-License-Identifier`. Phosphor Works Team is the only holder of the project's own work. A file ported from
  another project also keeps the upstream holder's line, and a contributor's line stays unless the contributor
  agrees to remove it.
- Apps, their tests and their tools are `GPL-3.0-or-later`. Libraries, including their own tests, are
  `LGPL-2.1-or-later`.
- A format with no comment syntax (JSON) has no header. `REUSE.toml` licenses such files where a repository has one.
- Code that moves from a GPL tree into an LGPL library is a relicense. It needs the agreement of every copyright
  holder. Check it before the move.

## C++ and QML

- C++20, `#pragma once`, `explicit` on single-argument constructors, `override` on virtuals.
- Members are `m_camelCase`. Classes are `PascalCase`, functions `camelCase`.
- `Q_EMIT`, `Q_SIGNALS:` and `Q_SLOTS:`. Emit a signal only when the value changed.
- QObjects are owned by their parent. Otherwise use `std::unique_ptr` or `QPointer`. Never use a manual `delete`.
- `QT_NO_CAST_FROM_ASCII` is on: use `QStringLiteral` for constants and paths, and `QLatin1String` for comparisons
  and JSON keys.
- Format C++ with `clang-format -i` and QML with `qmlformat -i`. Every C++ repository uses the shared
  `.clang-format`. The pre-commit hooks format the staged files.
- QML: Qt Quick 6, typed properties instead of `var`, `required property` for mandatory properties, and bindings
  instead of JavaScript assignments. List every QML file of a module in its `qt_add_qml_module`.
