---
name: build
description: "Configure, build and test Stria on top of phosphor-works:build. Covers GCC dev, ASan, Clang unity and non-unity builds, non-Linux test-guard checks, strict C11 and native verification and CTest discovery. Use when: build, rebuild, run tests, check warnings, before committing in Stria."
---

<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Build and test Stria

Follow `phosphor-works:build` first for build slots (`workspace/tools/run-slot`), memory limits and warning checks. This skill adds Stria's build matrix, portability probes and test rules.

## Build directories and presets

| Preset or directory | Compiler and flags | Purpose |
| --- | --- | --- |
| `dev` (`build/`) | GCC Debug, `BUILD_TESTING=ON` | Day-to-day builds of `stria-bootstrap`, `build/stria` and unit tests |
| `asan` (`build-asan/`) | GCC Debug + ASan and UBSan (`-O1`) | Memory safety and UB checks before every pull request |
| `relwithdebinfo` (`build-relwithdebinfo/`) | Optimized with debug info | Matches release CI optimization level |
| `build-clang-unity` | `clang++`, `-DBUILD_TESTING=ON -DCMAKE_UNITY_BUILD=ON -DCMAKE_UNITY_BUILD_BATCH_SIZE=0` | Catches single-batch unity ODR and anonymous-namespace collisions |
| `build-clang-nonunity` | `clang++`, `-DBUILD_TESTING=ON -DCMAKE_UNITY_BUILD=OFF` | Catches Clang `-Wunused-*` warnings that unity builds hide |

## Standard verification commands

Run all builds and tests through `run-slot`. From a main checkout, use `../workspace/tools/run-slot`. From a worktree under `../.worktrees/<set>/Stria`, use `../../../workspace/tools/run-slot`.

```sh
../../../workspace/tools/run-slot bash -c '
set -euo pipefail
cmake --preset dev
cmake --build --preset dev -j12
ctest --preset dev --output-on-failure --no-tests=error -j12
'
```

Before opening a pull request, run ASan (`-j8`) and Clang unity and non-unity checks too:

```sh
../../../workspace/tools/run-slot bash -c '
set -euo pipefail
cmake --preset asan
cmake --build --preset asan -j8
ctest --preset asan --output-on-failure --no-tests=error -j12
cmake -B build-clang-unity -G Ninja -DCMAKE_CXX_COMPILER=clang++ -DBUILD_TESTING=ON -DCMAKE_UNITY_BUILD=ON -DCMAKE_UNITY_BUILD_BATCH_SIZE=0
cmake --build build-clang-unity -j12
ctest --test-dir build-clang-unity --output-on-failure --no-tests=error -j12
rm -rf build-clang-unity
cmake -B build-clang-nonunity -G Ninja -DCMAKE_CXX_COMPILER=clang++ -DBUILD_TESTING=ON -DCMAKE_UNITY_BUILD=OFF
cmake --build build-clang-nonunity -j12
rm -rf build-clang-nonunity
'
```

When changing `tests/*.cpp`, probe non-Linux guards with `build/compile_commands.json` flags plus `-U__linux__ -U__x86_64__ -fsyntax-only -Werror`. Those flags supply `-DSTRIA_*` definitions and `-Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wno-sign-conversion`.

```sh
python3 -c '
import json, shlex, subprocess, sys
cmd = next(e["command"] for e in json.load(open("build/compile_commands.json")) if e["file"].endswith(sys.argv[1]))
raw = shlex.split(cmd)[1:]
args, skip = [], False
for a in raw:
    if skip:
        skip = False
        continue
    if a == "-o":
        skip = True
        continue
    if a != "-c":
        args.append(a)
subprocess.run(["clang++", *args, "-U__linux__", "-U__x86_64__", "-fsyntax-only", "-Werror"], check=True)
' tests/<ChangedTest>.cpp
```

## Rules

- For manual CMake configures, pass `-DBUILD_TESTING=ON` so `gtest_discover_tests` registers `stria_tests`.
- Target warnings are `-Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wno-sign-conversion`. Require zero warnings on both GCC and Clang.
- Do not write `using namespace *Detail;` at file, namespace or anonymous-namespace scope in `src/*.cpp`. Keep `*Detail` inside `namespace { ... }` and qualify helper names explicitly.
- Guard `ensureSelfHostNative()` and Linux x86-64 helpers under `#if defined(__linux__) && defined(__x86_64__)`. Keep portable helpers outside that guard.
- After checking `has_value()`, use `selfHost->native` instead of `.gen2`. Use `ensureSelfHostGen2()` when a test needs `.gen2`.
- In incremental Ninja tests, leave output mtimes intact. When `input_mtime <= output_mtime`, advance only the edited input mtime.
- When debugging with `gdb -batch`, write `commands ... end` blocks to a scratch `.gdb` file and pass `-x <file>`. Never pass `-ex "commands"`.
- Format all modified C++ files with `clang-format -i src/*.h src/*.cpp tests/*.h tests/*.cpp` before committing.
- Keep `stria_core` and `stria-bootstrap` free of Qt and external runtime dependencies.
