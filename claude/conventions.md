<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# phosphor-works conventions

These rules apply to every phosphor-works repository. Each repository's `CLAUDE.md` starts with the shared block
that `workspace/tools/sync` writes from `workspace/sync/claude-header.md` (change it there, never in a repo). Its own
sections follow in order: `Overview`, `Layout` and `Build and test` (required), then `Rules`, `Code`,
`Skills and agents`, `Other repositories` and `Where things are` (optional). Add only what this file does not say,
and resolve any disagreement by updating one file. `tools/sync --check` reports drift and section errors.

## The repositories

- Every repository is a sibling checkout under one folder (`vcs import --skip-existing --input workspace.repos ..`).
- Each repository builds and runs only its own tests. An app never builds library tests, and the `workspace`
  superbuild builds no tests.
- Use the `workspace` superbuild to change a library and an app together. Run `cmake --workflow --preset dev` for all
  repos, or `--preset plasmazones`, `lambent`, `afterglow`, `facet`, `phosphor`, `lumen`, `mullion`, or `lanthorn` (each with `-asan`) for one app.
- A cross-repository change is a change set with one branch name per repo. `workspace/tools/change` manages sets
  (`start`, `path`, `push`, `status`, `clean`) using worktrees under `../.worktrees/<set>/<repo>`. Merge libraries
  first. Move pins with `tools/change pin LIBRARY COMMIT`, which updates VERSION, URL, FILE, and SHA256 in
  `cmake/<Project>Dependencies.cmake` and Nix recipes. Recipes in `packaging` hold no pins (workflows inject them).
  Pin suite repos under `${PHOSPHOR_FORGE}`, never a literal URL. `tools/sync` sets its default from `"forge"` in
  `sync/repos.json`, and `-DPHOSPHOR_FORGE=<url>` overrides it. Use `-DCPM_<library>_SOURCE=<dir>` for a local
  checkout. Apps must pin `phosphor-libs` at the same commit their libraries pin. `tools/sync --check`,
  `tools/change push`, and the shared CI `Pins` job enforce parity.
- Each library repository tracks its SemVer version in `project()` of `CMakeLists.txt`, a `vX.Y.Z` tag and
  `CHANGELOG.md` (`Unreleased` -> release -> tag on `main` or `vX.Y`). While major is 0, API or ABI breaks bump
  minor, and other releases bump patch. `packaging` packages each tag. Apps still pin a commit.
- Repositories with numbered releases keep a `vX.Y` branch cut at `vX.Y.0` for patch releases. Merge a fix to `main`
  first. Cherry-pick it to `vX.Y` in a pull request from its own branch, then tag `vX.Y.Z` on `vX.Y`. CI runs on
  pushes to `main` and `v[0-9]+.[0-9]+`.
- A library repository names no app in code, tests, CMake, docs or comments (`tools/check-app-names.py` fails CI, with
  `CHANGELOG.md` release history as the only exception). Pass app-specific values as parameters or registrations.
- Fix repository problems in that repository, never with a workaround in `workspace`.
- Edit Claude plugins in `workspace/plugins/`, never in `~/.claude/plugins/`.
- Record traps that cost a session in `workspace/plugins/phosphor-works/lessons/` via `phosphor-works:record-lesson`,
  not as `CLAUDE.md` bullets.

## How to work

- Do what was asked, and nothing more. Ask only about real decisions. When the next step is clear, do it.
- Solve the root cause. Do not add workarounds, TODOs or temporary fixes.
- Read a file before you edit it. Put temporary files in the session scratchpad, never in a repository.
- Trust what the user says they did (installed, restarted, tested). Do not question it.
- Never use `sudo` or install into the system. To check an install layout, install under `/tmp` (`DESTDIR` or
  `--prefix`). Tell the user when a task needs a system package.
- Never touch the user's running desktop or apps: no D-Bus calls to their session, no restarts, no `pkill` or
  `killall`. Test in a nested session with its own bus and display. Stop only processes you started with
  `pgrep -a NAME` followed by `kill PID`, never `kill $(pgrep -f ...)`.
- Never commit secrets, credentials or `.env` files, and never put a token in a command line or log.
- The Bash tool runs zsh. Quote a glob that can match nothing (`'*.md'`), and do not start a word with `=`.
- Run every build, test run and measurement through `workspace/tools/run-slot <command>`. It acquires one of 3 build
  slots and enforces `MemoryMax=15G` with no swap, so the kernel stops only the build at the cap. A third run can
  wait for free memory while a slot is free (`run-slot --status` gives the reason). Use
  `run-slot --exclusive <command>` for measurements. `run-slot --status` shows holders (`RUN_SLOT_HOLDER`).
- Memory limits job counts (~2.5 GB per large test file). Use `-j12` for Debug and `ctest`, `-j8` for
  `relwithdebinfo` or full Afterglow builds, and `-j4` for Afterglow `asan`. Presets default to 6 build jobs and 3
  test jobs for CI.
- A change is finished when it builds with zero warnings and its tests pass. Verify visible or behavioral changes
  live where the repository's verify skill says so.
- Review code changes before opening a pull request. Run the owning reviewer agents in parallel (`<app>:*-reviewer`
  first, else `phosphor-works:*-reviewer`) on the diff and goal only. Fix every real finding (with a test for bugs)
  and re-run reviewers on changes until clean. List findings and fixes in the pull request body. Run
  `phosphor-works:code-audit` only when asked.
- Shared git hooks (`lefthook/common.yml`, installed via `lefthook install` or `workspace/tools/setup`) run
  `clang-format`, `qmlformat` and commit-message checks on staged files.
- `.clang-format`, `.editorconfig`, `CMakePresets.json`, `CONTRIBUTING.md` and shared hooks come from
  `workspace/tools/sync`. Change them in `workspace`, never in a repository. Every C++ repo has presets `dev`
  (Debug, `build/`), `release`, `relwithdebinfo` and `asan`.
- Shared C++ CI lives in `workspace/.github/workflows/cpp-ci.yml`, and PlasmaZones adds repo-specific jobs. Warnings
  fail the build, lint checks tracked C++ and QML, and the `Pins` job checks pin parity. `tools/sync` pins the shared
  CI and hook tag across repos.
- Example programs live in root `examples/` behind default-OFF options (`PHOSPHOR_LIBS_BUILD_EXAMPLES`,
  `PHOSPHOR_SHELL_LIBS_BUILD_EXAMPLES`). Tests build their own fixtures or read examples as data.
- Work in worktrees of your own (`workspace/tools/change start NAME REPO...`). Main checkouts (`../<repo>`) stay on
  `main` and are write-protected by the command guard. Run a set's superbuild from its workspace worktree or with
  `-DWORKSPACE_CHANGE_SET=<set>`.
- Work on a branch. Never push to `main`. Stage files by name, never `git add -A` or `git add .`.
- Land work through a pull request. Merge your own PR when green with `workspace/tools/pr-wait`
  (`phosphor-works:pr-wait`), never a custom poll loop. Fix flaky checks instead of re-running. Repositories merge by
  rebase only (no merge commits, Conventional Commits). Rebase conflicts onto `origin/main` and push with
  `git push --force-with-lease origin BRANCH`. Never merge `main` into a branch or force-push `main`. Leave pull
  requests opened by others alone.

## Stacked pull requests

Use `gh stack` for chained pull requests in one repository and merge from the bottom up only. See
[`workspace/claude/stacked-prs.md`](stacked-prs.md) for setup, linking and rebase commands.

## Issues

Planned work across the suite is an issue in the `workspace` repository with these labels:

| Label | When |
| --- | --- |
| Type: `bug`, `enhancement`, `documentation` or `decision` | Always one (`decision` blocks work until resolved). |
| `repo: NAME` | One per affected repository. |
| `area: ci`, `area: packaging`, `area: testing`, `area: performance` | When applicable. |
| Milestone (`Packaging phase 0`, `PlasmaZones 4.0 (Facet)`, `Phosphor compositor`, `Settings redesign`) | When part of that plan. |

Open issues via the browser form or `gh issue create -R phosphorworks/workspace --label "repo: NAME" --label <type>`.
The command guard blocks a workspace issue missing a `repo:` or type label (issues without them get `needs-triage`).

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) in every repository:

- Subject: `<type>(<scope>): <description>` (optional scope, `!` for a breaking change).
- Types: `feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`, `revert`.
- Imperative mood, lowercase, no trailing period.
- Body explains what changed, why and how you verified it against the staged diff. Merge and revert commits keep git's
  subject.

## Writing

Write all user-facing, developer, plugin and commit text in controlled English (ASD-STE100). Use active voice,
present tense, American spelling and consistent terms. Keep procedural sentences to 20 words or fewer and descriptive
sentences to 25 words or fewer. Do not join clauses with em dashes, semicolons, or spaced hyphens. Avoid dramatic
colons, rule-of-three lists, and "not just X, but Y". Keep code, commands, paths and identifiers exact.
See [`workspace/claude/writing-and-docs.md`](writing-and-docs.md) for the complete writing rules.

## Documents

Start every README and `docs/` page with SPDX comments, a `#` title, and an intro paragraph. Follow the standard `##`
section shapes that `tools/sync --check` enforces. Keep READMEs to purpose, main features, shortest build and install
steps, and links. Never put plans, audits, status reports or TODOs in repository docs. See
[`workspace/claude/writing-and-docs.md`](writing-and-docs.md) for the section shape table and rules.

## Licenses

- Every file that supports comments starts with `SPDX-FileCopyrightText: 2026 Phosphor Works Team` and an
  `SPDX-License-Identifier`. Keep upstream and contributor copyright lines intact.
- Apps, their tests and their tools are `GPL-3.0-or-later`. Libraries and their tests are `LGPL-2.1-or-later`.
- Commentless formats (such as JSON) carry no header. License them in `REUSE.toml` where present.
- Moving code from a GPL tree into an LGPL library is a relicense and requires every copyright holder's agreement.

## C++ and QML

- C++23, `#pragma once`, `explicit` on single-argument constructors, `override` on virtuals.
- A new function that returns a value or the reason of a failure returns `std::expected`. It has no error
  out-parameter. Do not convert an old function because of this rule. These keep their form in new code too:
  - A signature that QML or D-Bus uses.
  - A result type that has more than two outcomes, or that holds more than the reason after a failure.
  - A predicate that gives a reason for a "no".
- A method that moc handles (`Q_INVOKABLE`, a slot or a signal) has no explicit object parameter (`this auto& self`).
  moc leaves such a `Q_INVOKABLE` out without an error, so the call fails at run time.
- Use `std::ranges::contains()`, the `contains()` of `std::string` and `std::move_only_function` in new code and when a
  file changes anyway. Do not make a sweep.
- A release branch keeps the C++ standard that it was cut with. A fix that also goes to a C++20 release branch uses
  no C++23 feature.
- Members are `m_camelCase`. Classes are `PascalCase`, functions `camelCase`.
- `Q_EMIT`, `Q_SIGNALS:` and `Q_SLOTS:`. Emit a signal only when the value changed.
- QObjects are owned by their parent. Otherwise use `std::unique_ptr` or `QPointer`. Never use a manual `delete`.
- `QT_NO_CAST_FROM_ASCII` is on: use `QStringLiteral` for constants and paths, and `QLatin1String` for comparisons
  and JSON keys.
- Format C++ with `clang-format -i` and QML with `qmlformat -i`. Every C++ repository uses the shared
  `.clang-format`. The pre-commit hooks format the staged files.
- QML: Qt Quick 6, typed properties instead of `var`, `required property` for mandatory properties, and bindings
  instead of JavaScript assignments. List every QML file of a module in its `qt_add_qml_module`.
