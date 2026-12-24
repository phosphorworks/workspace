---
name: build
description: "Configure, build and test Stria on top of phosphor-works:build. Covers GCC dev, ASan, Clang unity builds, strict C11 codegen verification and CTest discovery. Use when: build, rebuild, run tests, check warnings, before committing in Stria."
---

<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Build and test Stria

Follow `phosphor-works:build` first for build slots (`workspace/tools/run-slot`), memory limits and warning checks. This skill adds Stria's own build matrix and C11 checks.

## Build directories and presets

| Preset or directory | Compiler and flags | Purpose |
| --- | --- | --- |
| `dev` (`build/`) | GCC Debug, `BUILD_TESTING=ON` | Day-to-day builds and unit tests |
| `asan` (`build-asan/`) | GCC Debug + ASan/UBSan (`-O1`) | Memory safety and UB checks before every PR |
| `relwithdebinfo` (`build-relwithdebinfo/`) | Optimized with debug info | Matches release CI optimization level |
| `build-clang-unity` | `clang++`, `-DBUILD_TESTING=ON -DCMAKE_UNITY_BUILD=ON` | Catches Clang warnings and unity ODR/anonymous-namespace collisions |

## Standard verification commands

Run all builds and test suites through `run-slot`. From a main checkout use `../workspace/tools/run-slot`. From a worktree under `../.worktrees/<set>/Stria` use `../../../workspace/tools/run-slot`.

```sh
../../../workspace/tools/run-slot bash -c '
set -euo pipefail
cmake --preset dev
cmake --build --preset dev -j12
ctest --preset dev --output-on-failure --no-tests=error -j12
'
```

Before opening a pull request, run ASan (`-j10`) and Clang unity builds too:

```sh
../../../workspace/tools/run-slot bash -c '
set -euo pipefail
cmake --preset asan
cmake --build --preset asan -j10
ctest --preset asan --output-on-failure --no-tests=error -j12
cmake -B build-clang-unity -G Ninja -DCMAKE_CXX_COMPILER=clang++ -DBUILD_TESTING=ON -DCMAKE_UNITY_BUILD=ON
cmake --build build-clang-unity -j12
ctest --test-dir build-clang-unity --output-on-failure --no-tests=error -j12
rm -rf build-clang-unity
'
```

## Rules

- Pass `-DBUILD_TESTING=ON` (not a custom flag) for manual CMake configures so `gtest_discover_tests` registers `stria_tests`.
- Target warnings are `-Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wno-sign-conversion`. Zero warnings are required on both GCC and Clang.
- Format all modified C++ files with `clang-format -i src/*.h src/*.cpp tests/*.h tests/*.cpp` before committing.
- Keep `stria_core` free of Qt and external runtime dependencies.
