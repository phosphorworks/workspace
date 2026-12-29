---
name: build
description: "Configure, build and test any phosphor-works repository (an app, a library or the workspace superbuild) and decide when a build is green. Covers the presets, the memory cap, the configure flags that make a suite silently run nothing, the warning check that replaces the exit code, the non-unity and shared-PCH gates, and the pinned dependencies. Use when: build, rebuild, run the tests, run ctest, does it compile, is it green, check the build, before committing."
---

<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Build and test a phosphor-works repository

Run every command from the repository root. When the repository has an app build skill (`plasmazones:build`,
`afterglow:build`, `stria:build`), follow this skill first, then that one. Lambent and the libraries need only this
skill and their `CLAUDE.md`.

`BUILD_TESTING` defaults to `OFF` in every repository and **fails as success**. A build dir configured without it
produces no tests at all, and plain `ctest` then prints "No tests were found" and exits 0, which reads like a pass.
Most of what follows exists because that failure mode is invisible.

## Presets

Use a preset. A preset turns on `BUILD_TESTING` and picks the generator (Ninja) and the build dir.

| Repository | Configure presets | Build dir | Notes |
| --- | --- | --- | --- |
| Every C++ repository: PlasmaZones, Afterglow, Lambent, Facet, Phosphor, Lumen, Mullion, Lanthorn, Stria, phosphor-libs, phosphor-engine-libs, phosphor-shell-libs, phosphor-components, phosphor-bots | `dev` (Debug), `release`, `relwithdebinfo`, `asan` (ASan and UBSan at `-O1`) | `build`, else `build-<preset>` | One shared file that `workspace/tools/sync` writes. Each preset has a build, test and workflow preset: `cmake --workflow --preset dev` configures, builds and tests. The build presets run 6 jobs and the test presets 3. The test presets set `noTestsAction` to `error`. PlasmaZones also turns on `PLASMAZONES_BUILD_TOOLS`, Afterglow `AFTERGLOW_BUILD_TOOLS`. |
| `workspace` superbuild | `dev` (Debug), `release`, `relwithdebinfo`, `asan`, and one app alone: `plasmazones`, `lambent`, `afterglow`, `facet`, `phosphor`, `lumen`, `mullion`, `lanthorn`, each with an `-asan` twin | `build`, else `build-<preset>` | Builds every library from its sibling checkout, and no tests. Builds run 6 jobs. |

Read the repository's `CMakePresets.json` when you need more: presets change, and this table can fall behind.

The superbuild is for a change that spans a library and an app. It builds each library from the sibling checkout
in place of the commit the app pins (it sets `CPM_<library>_SOURCE`), and CPM prints one expected "version
overridden" warning per library. An app's own presets build the pinned commits, as its CI and packages do. A
failure in the superbuild that an app's CI does not show usually means that app's pin is behind a library's `main`.
It builds no tests: run each repository's tests in its own build, a library's against its own tree and an app's
against the library checkout (`-DCPM_<library>_SOURCE`).

## Check what a build dir is

Check what a dir actually is before you trust a green result from it:

```bash
grep -E "^(BUILD_TESTING|CMAKE_BUILD_TYPE|CMAKE_UNITY_BUILD|ENABLE_PCH|CMAKE_GENERATOR):" build*/CMakeCache.txt
```

A dir configured by hand without `-DBUILD_TESTING=ON` is the one that runs nothing. Reconfigure it with the preset,
or pass `-DBUILD_TESTING=ON`.

## The build slots, the memory cap and the job count

The machine has 64 GB and 32 CPUs. Without a cap, systemd-oomd stops the whole unit the session runs in, which can
be the user's desktop session or the user's terminal with all its windows. Inside a scope, the kernel stops only the
build at the cap. Several sessions can work at the same time, so build slots limit how many builds run together.

- Run every build, test run and measurement through `workspace/tools/run-slot`:
  `../workspace/tools/run-slot <command>` from a main checkout, and `../../../workspace/tools/run-slot <command>`
  from a worktree (`../.worktrees/<set>/<repo>`).
- `run-slot` takes one of 3 slots and waits while all are in use. The runs that wait get the free slots in the
  order in which they started to wait. If you end a run that waits and start it again, it goes to the end of the
  queue. `run-slot` runs the command in a systemd scope with `MemoryMax=15G` and no swap. It releases the slot when
  the command ends, so run only the step in it, and read the results or edit code after it.
- A third run beside two others starts only when 15 GiB of memory are available and the newest run is 60 seconds
  old. So a slot can be free while a run waits. `run-slot --status` then gives the reason.
- When the command ends, `run-slot` stops each process that the command left in its scope. Start a session that must
  continue to run, such as a nested compositor or a server, outside `run-slot`. Use its own tool (such as
  `workspace/tools/nested-phosphor start` or `tools/nested-kwin/run-nested.sh` of PlasmaZones) or an Afterglow pane.
- Run a measurement (a benchmark, a profile, a timing comparison) with `run-slot --exclusive <command>`. It takes
  every slot for the whole phase, so that no build of another session runs beside it and changes the numbers. When it
  has the first place for 30 minutes and another run waits, it goes to the end of the queue.
- `run-slot --exclusive` does not own the GPU. It prints `run-slot: warning: GPU ...` when it starts with the
  memory of a GPU 85% full or more. It prints the same when the memory in use changes by 4 GiB or more during the
  run. A run is at risk mostly in the minutes after another process filled the memory. After a warning, repeat a
  measurement that uses that GPU when the memory is steady for 5 minutes. Never stop the process that holds the
  GPU.
- Slot 1 is the lock file `~/.cache/phosphor-works-tmp/build.lock`, so a session that still runs
  `flock ~/.cache/phosphor-works-tmp/build.lock <command>` takes slot 1 only.
- `run-slot --status` shows the command, the directory and the holder name of each slot, and each run that waits.
  The holder name is the text of `RUN_SLOT_HOLDER` in the environment of the run. A slot shows `idle 6m` when the
  CPU time of its scope did not grow for 6 minutes, measured from one `--status` to the next, so the first
  `--status` never shows it. `--status --json` prints the same for a program.
- `run-slot --free N` stops the scope of the run that holds slot N, and nothing else. Use it only on a run of your
  own session, or when the user asks. It refuses an `--exclusive` run. Never stop a build with `pkill` or `killall`.
- Memory limits the job count, not the CPUs. Some test files need about 2.5 GB each to compile.
  - Use `-j12` for a Debug build.
  - Use `-j8` for a `relwithdebinfo` or `release` build, an `asan` build, or a whole Afterglow build with its tests.
  - Use `-j4` for Afterglow's `asan` build (see `afterglow:build`), because its instrumented compiles need more memory.
    The `asan` preset runs 6 jobs, which need more than the 15 GB cap, so always pass `-j4`.
    Do the same for the `asan` and `afterglow-asan` presets of the superbuild, which compile Afterglow too.
  - The build presets run 6 jobs, because the CI builds with them. Pass `-j12` for a Debug build, `-j4` for Afterglow's
    `asan` build, and `-j8` for any other build. Never pass `$(nproc)`, because 32 jobs fill the 15 GB cap.
  - The test presets run 3 jobs, because the CI runs `ctest` with them on runners of 4 CPUs. Pass `-j12` to `ctest`
    on this machine.
- Count the jobs that a build starts beside the main one (an `ExternalProject` or a codec build) in the job count.

## Build

```bash
../workspace/tools/run-slot cmake --build --preset dev -j12 2>&1 | tee <scratchpad>/build.log | tail -5
grep -c "warning:" <scratchpad>/build.log
grep -c "error:" <scratchpad>/build.log
```

`<scratchpad>` is the session scratchpad directory. Never write logs into the repository or into `/tmp`.

To see every file that does not compile in one run, keep going past the first error with
`cmake --build --preset dev -- -k 0`, as the libraries' CI does. Only Ninja takes `-k 0`. The Unix Makefiles
generator rejects it.

## The build is not green just because it has no errors

The repositories build with `-Wall -Wextra` (KDECompilerSettings, and `-Wpedantic` in Afterglow) and **not**
`-Werror`. The exit code and an error-only grep sail straight past warnings, and the user treats a warning as a
defect.

- Zero warnings is the bar. Check the count of `warning:` in the log, not the pipeline's exit status: `grep -c`
  exits 1 on zero matches.
- An incremental build only re-surfaces warnings for the files it recompiled. After a batch of edits, `touch` the
  changed files and rebuild before you claim the build is warning-clean.
- Known trap: a trailing member added to a brace-initialized aggregate needs a `= {}` default member initializer,
  or every site that omits the initializer warns.

## Test

```bash
../workspace/tools/run-slot ctest --test-dir build --output-on-failure --no-tests=error -j12 2>&1 | tail -15
```

- `--no-tests=error` turns "No tests were found" into a failure. Always pass it, also with `-R PATTERN`: a pattern
  that matches nothing is the same silent pass.
- Use `-R PATTERN` while you work, and run the whole suite before a commit.
- The libraries' and Lambent's CI run `ctest` with `QT_QPA_PLATFORM=offscreen`. A test that passes locally and
  fails in CI can need a display that CI does not have.

### Test isolation

The phosphor-libs CMake helper `PhosphorTestIsolation.cmake` gives each test a private D-Bus, a private XDG
tree and a `HOME` of its own in the build tree (`test-home/<test>`). The trees reach it through
`PHOSPHOR_LIBS_CMAKE_DIR`. Each test tree calls `phosphor_apply_directory_test_isolation()` at the bottom of its tests
`CMakeLists.txt`. `phosphor_check_test_isolation()`, last in each root `CMakeLists.txt`, stops the configure when a
test runs without the isolation.

- The test launcher is `dbus-run-session` with `test-session-bus.conf`. That conf declares **no** service dirs on
  purpose. A stock `dbus-run-session` still reads the standard service dirs, so an installed daemon gets activated
  on the private bus, holds the test's stdout pipe open, and **ctest hangs after the test passes**.
- Without the XDG half, a test that resolves a config or data path writes into the user's real `~/.config` and
  `~/.local/share`.
- Without the `HOME`, a test that calls `QStandardPaths::setTestModeEnabled(true)` writes into the user's real
  `~/.qttest`, because the test mode ignores `XDG_*_HOME`.
- Each test gets an `XDG_DATA_DIRS` of its own sandbox. It holds only the system MIME database and the Vulkan
  drivers and explicit layers. Without it, a test loads data that a package installed on this machine (such as
  `/usr/share/phosphor-works/algorithms`), and it passes here but fails in CI. A test that reads data names its
  folders with `phosphor_add_test_data_dirs()`, or with `DATA_DIRS` of `phosphor_gtest_discover_tests()`. The
  configure stops when a test sets `XDG_DATA_DIRS` in its `ENVIRONMENT` or `ENVIRONMENT_MODIFICATION`.
- A test whose command is not a target, or a project whose tests start their own buses (Phosphor), uses
  `phosphor_apply_command_test_isolation()`. Such a project calls `phosphor_check_test_isolation(NO_LAUNCHER)`.
- Add a new test ABOVE the sweep, so the sweep picks it up. A test registered below that line gets no launcher and
  no XDG sandbox.
- A library test tree that walks up to the module with a relative path (`../../../cmake/`) falls back to a stand-in
  that silently un-isolates when the path is wrong, and CI stays green. Count the levels against the caller.

## Non-unity is a separate gate

Every repository but Afterglow builds as unity by default (`CMAKE_UNITY_BUILD`, or `PLASMAZONES_UNITY_BUILD` and
`LAMBENT_UNITY_BUILD` inside a superbuild). A unity blob pulls a symbol in from whichever sibling file happens to
include it. A file can therefore call something it never included and stay green, and only a packager's non-unity
build fails. The worst shape is not a missing include but a real cross-file dependency on a function with internal
linkage (a `static` or a function in an anonymous namespace), which links only under unity.

Test sources have a second hole of the same kind. Every test target reuses one shared precompiled header
(`PhosphorTestPch.cmake` in phosphor-libs, through `phosphor_share_test_pch()`, switched by `ENABLE_PCH`), so a
test can use a QtCore or standard header that it never included.

After a change to library, engine or app sources, or to tests, build a non-unity tree without the PCH:

```bash
cmake --preset dev -B build-nounity -DCMAKE_UNITY_BUILD=OFF -DENABLE_PCH=OFF
../workspace/tools/run-slot cmake --build build-nounity -j12
```

Every C++ repository uses the `dev` preset. Afterglow's own tree does
not build as unity, so this gate does not apply to it. A repository with no
`ENABLE_PCH` option reports it as an unused variable, which is harmless.

## Pinned dependencies

- Each repository pins its dependencies (the libraries it uses, Luau, jsoncons and others) in
  `cmake/<Project>Dependencies.cmake`. The first configure of a fresh tree downloads the pinned archives with CPM
  into `.cache/cpm`, which every build dir of that repository shares.
- With no network, pass `-DPHOSPHOR_DEPS_ARCHIVES=<dir>` holding the archives, filled beforehand with
  `cmake -DPHOSPHOR_DEPS_FETCH=<dir> -P cmake/<Project>Dependencies.cmake`.
- To build against a library change before the pin moves, use the `workspace` superbuild, or pass
  `-DCPM_<library>_SOURCE=<checkout>` to one build dir.
- Move a pin after the library change merges: VERSION, URL, FILE and SHA256 together, with the hash of the
  downloaded archive. Repeat it in the Nix recipe where the repository has one (`nix/package.nix` in PlasmaZones,
  `packaging/nix/package.nix` in Lambent). The recipes of the packaging repository need no change: its workflows
  write the pins of the tree that they build.
- Never edit a checkout that a build dir compiles from. A library change goes through that library's branch and
  pull request.

## Never install

Never install (`cmake --install`, the `install` target), and never use `sudo`. The user installs the apps. The one
exception: `cmake --install` into a temporary directory (`--prefix` or `DESTDIR` under `/tmp`) to check the install
layout.

Never `pkill` or `killall` an app's process name: that kills the user's real desktop process. Kill only test
binaries from the build tree, by PID.

## Subagents never build

Reviewer and audit subagents must **not** run `ctest`, `cmake --build`, extra `cmake` configures or the test
binaries. Six agents doing that at the same time once spawned enough daemon activations to crash the machine, and
parallel builds give results that nobody can attribute. Reviewers read and grep. A single compiled standalone probe
is fine. The main session runs the build and the suite once, serially. A `coder` subagent may build and test through
`workspace/tools/run-slot` in its own delegated worktree. Never build concurrently in a build directory that another
agent uses.

## Green does not mean it works

A passing suite is not evidence that a change in behavior is right. Invariants that matter have been caught by live
verification and by invariant checks, not by the unit suite. Verify a visible or behavioral change live, as the
repository's verify skill or `CLAUDE.md` says (`plasmazones:verify-live`, `afterglow:verify-live`, Lambent's
`scripts/nested-shell/`). The commit message says what you ran.
