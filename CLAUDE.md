<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

<!-- BEGIN shared: tools/sync writes this block from workspace/sync/claude-header.md. Change it there. -->
# workspace

This file has two parts. The rules that every phosphor-works repository follows come first, from the conventions of
the workspace repository, imported below. The sections after them belong to this repository only: what it is, its
layout, how to build and test it, and its own rules, code, skills and agents, and links to the other repositories.
A section here does not repeat a convention. When a section and the conventions disagree, change one of them so
that they agree.

The Claude Code tooling comes from the plugins that `.claude/settings.json` enables and `workspace/tools/setup`
installs. The `phosphor-works` plugin has the command guard, the shared skills (`phosphor-works:build`, `debug`,
`code-audit`, `record-lesson`, `new-repo`), the shared reviewers, and the lesson index, which adds the lessons that
fit each prompt.

@claude/conventions.md
<!-- END shared -->

## Overview

The dev workspace of the phosphor-works repos: the manifest that clones them side by side, the CMake superbuild
that builds them in one tree, the CI and tooling they share, and the Claude Code plugins every repo uses. It is for
development only. `packaging` owns releases, rebuild watching and CI images, and never builds through this repo.

## Layout

| Path | What |
| --- | --- |
| `workspace.repos` | The vcstool manifest of every repo, cloned as siblings of this one |
| `CMakeLists.txt`, `CMakePresets.json` | The superbuild and its presets: everything (`dev`, `release`, `relwithdebinfo`, `asan`) or one app against the sibling libraries (`plasmazones`, `lambent`, `afterglow`, `facet`, `phosphor`, `lumen`, `mullion`, `lanthorn`, each with `-asan`) |
| `tools/setup` | Clones the missing repos, registers this checkout as the plugin marketplace, installs the plugins in each repo, configures Antigravity (`tools/agy-setup`) and sets up the lesson index. It repeats the marketplace and plugin steps for each Claude Code configuration directory that the list `phosphor-works/claude-config-dirs` in `$XDG_CONFIG_HOME` (or `~/.config`) names |
| `tools/agy-setup` | Writes local `.agents/` rules (including `.claude/rules/` and domain-scoped lessons), skills, subagents and hooks for each checkout and worktree. `tools/test_agy_setup.py` tests it |
| `tools/snapshot` | The exact commit of every repo, as a vcstool manifest |
| `tools/probes/` | Small programs that `probes.yml` runs on the runners, such as the lavapipe dma-buf import that Phosphor's CI needs |
| `LICENSES/` | The license texts (REUSE): `GPL-3.0-or-later` for this repo's code, `CC0-1.0` for its configuration, and `LGPL-2.1-or-later`, which `tools/new-repo` copies into a library repository with the other two |
| `tools/new-repo`, `templates/` (except `afterglow-package/`) | A new library repository or program, generated from the templates with every convention, and registered here and in the issue forms (`phosphor-works:new-repo`). `tools/test_new_repo.py` tests the registration |
| `tools/new-package`, `templates/afterglow-package/` | A new Afterglow package (`package.json`, the entry module, a README with the release steps, and a check of what `afterglow pkg add` refuses), generated from the template. `tools/test_new_package.py` tests it |
| `tools/run-slot` | Runs a build, a test run or a measurement in one of the 3 build slots of the machine, inside a 15 GB memory cap (`--exclusive` takes every slot for a measurement). The waiters get the slots in their order, and a third run also needs 15 GiB of available memory. An exclusive run warns when the memory of a GPU is full or changes by 4 GiB or more. `--status` shows who holds each slot and who waits (`--json` for programs), and `--free N` stops the run that holds slot N. `tools/test_run_slot.py` tests it |
| `tools/nix-ci/` | Lets the Nix jobs of `cpp-ci.yml` compile through ccache in the Nix sandbox, so that a job compiles only what changed. `tools/test_nix_ci.py` tests it |
| `tools/pr-wait` | Waits for the checks of pull requests, fails fast on the first failure, and rebase-merges them when green (`--merge`, `--in-order` for a change set). Each run keeps a state file, which `--status` shows (`--json` for programs). `tools/test_pr_wait.py` tests it |
| `tools/change` | Change sets: the branch in a worktree of each repo (`../.worktrees/<set>/<repo>`), the linked pull requests, the status of the set, moving a pin in every repo of the set, the superbuild of the set. `tools/test_change.py` tests `push` |
| `tools/nested-phosphor` | Isolated nested Phosphor compositor harness for testing the suite with a private `HOME`, `XDG_*`, D-Bus session bus and empty system bus. It launches optional Lambent and suite apps, captures frames, and stops processes by verified PID. The programs that it starts cannot change the brightness of a real monitor or keyboard. It chooses each binary by one rule: the change set's build, then the newest build that holds the app's control tool. Phosphor loads the Vulkan validation layers only with `start --vulkan-validation`. `start --help` shows how to capture showcase media with no personal data (`--demo-identity`, `--seed-home`). `tools/test_nested_phosphor.py` tests it |
| `tools/sync`, `sync/` | The files every repo holds the same (`.clang-format`, `.editorconfig`, the check that no library repo names an app (`tools/check-app-names.py`), the generated `CMakePresets.json`, the shared block of each CLAUDE.md from `sync/claude-header.md`, each `CONTRIBUTING.md` from `sync/CONTRIBUTING.md` with the license table of the repo), the check that each repo's `lefthook.yml` pulls the shared hooks, the workspace tag (`ref`) that every repo uses the shared CI and hooks at, the address of the repositories (`forge`) that each pin file gives `PHOSPHOR_FORGE` as its default, the check that a repo pins the same commits as the libraries it pins (`--pins FILE` checks one pin file against the forge, for the Pins job of `cpp-ci.yml`), the check that each recipe of a repository bundles only archives that those pins name, and the check that no recipe of `packaging` names an archive. `tools/sync --check` reports drift, nightly too |
| `lefthook/common.yml` | The shared git hooks: clang-format, qmlformat, the Conventional Commits check |
| `claude/` | The shared conventions (`conventions.md`) and reference pages (`writing-and-docs.md`, `stacked-prs.md`) |
| `.claude-plugin/marketplace.json`, `plugins/` | The Claude Code plugins: `phosphor-works` (shared) and one per app |
| `plugins/phosphor-works/lessons/` | The lessons, one file each, that the lesson index searches |
| `.github/workflows/` | `cpp-ci.yml` (the CI every C++ repo calls), `cpp-ci-test.yml` (pull requests that change `cpp-ci.yml` or `tools/sync` run it from their branch against `phosphor-components`), `flake-update.yml` (weekly `flake.lock` pull requests in every repo with a flake), `superbuild.yml` (nightly, pull requests that change a build input with the change set of their branch, change sets by hand), `templates.yml` (generates a library repository and an app from `templates/` and checks and builds them, and checks that the issue forms list every repository, when the templates, the generator, the issue forms, `workspace.repos` or `tools/sync` change), `plugins.yml` and `probes.yml` (checks of what the GitHub-hosted runners can do, by hand or when a probe changes) |

## Build and test

### The superbuild

- It points each library's CPM package at the sibling checkout and adds the apps. In a change set, it takes each
  repo from the set's worktree where one exists: run it from the set's workspace worktree, or pass
  `-DWORKSPACE_CHANGE_SET=<set>` (the folder name under `../.worktrees/`). The first app that asks for a
  library adds it. Five "version overridden" warnings from CPM are expected.
- This file and `CMakeLists.txt` hold only what exists because several repos share one tree (no tests, one set of
  install directories).
- Check a change with a build, not a configure alone: `cmake --workflow --preset dev`. It builds no tests. Run the
  tests of each repository that the change touches in that repository's own build. The nightly CI builds
  `relwithdebinfo`, as the apps' own CI does.

### The plugins

Before a pull request that changes the plugins, run `claude plugin validate .` and
`claude plugin validate plugins/<plugin>`, `python3 -I plugins/phosphor-works/hooks/guard/test_guard.py`,
`python3 -I plugins/phosphor-works/hooks/test_agy_hook.py`, `python3 -I tools/test_agy_setup.py`, and
`sh plugins/phosphor-works/hooks/lessons/lessons.sh check`. The Plugins workflow runs the tests and checks.

### The tools

Before a pull request that changes `tools/run-slot`, run `python3 -I tools/test_run_slot.py` on a machine with a
user systemd. Its scope cases skip where `systemd-run --user --scope` does not work, so the Plugins workflow can
run only its lock cases.

## Rules

### The plugins

- Skills and agents are `plugins/<plugin>/skills/<name>/SKILL.md` and `plugins/<plugin>/agents/<name>.md`. The
  front matter `name` is the directory or file name, and users call them `<plugin>:<name>`.
- A shared reviewer holds what applies to the whole stack. What applies to one app's code goes to that app's
  `review-notes/<domain>.md`.
- The guard is `plugins/phosphor-works/hooks/guard/`: a shared core and `repos/<repo>.py` for each repo. It is a
  guardrail, not a security boundary: add rules for the plain commands a session types, never for unusual
  spellings. Add a case to `test_guard.py` with each rule.
- A plugin reads no file outside its own directory: an installed plugin is a copy in a cache.

### Repo settings

Each repo's `.claude/settings.json` enables its plugins from the GitHub marketplace. Commit it in the key order that
`claude plugin install` writes, or every install reorders it. When a repo joins the suite, add it to
`workspace.repos`, give it a `.claude/settings.json` and a CLAUDE.md with the shared block and the standard
sections (`tools/sync` writes the block), and add a `repos/<repo>.py` to the guard if it needs rules of its own.

## Other repositories

- An app joins the superbuild when its repo has a `CMakeLists.txt`. Add its single-app presets when it does.
