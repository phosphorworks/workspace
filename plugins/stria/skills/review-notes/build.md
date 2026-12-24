<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# Stria build, test and documentation review notes

Read by `phosphor-works:build-reviewer` in addition to its general checks.

## Partition coverage and hand-offs

- Covers `CMakeLists.txt`, `CMakePresets.json`, `cmake/StriaDependencies.cmake`, `REUSE.toml`, `LICENSES/`, `.github/workflows/ci.yml`, `.github/ci/arch-packages.txt`, `README.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `docs/**` and test target wiring in `tests/`.
- Hand-offs: compiler frontend logic goes to `stria:frontend-reviewer`, semantic analysis to `stria:sema-reviewer`, C11 codegen to `stria:codegen-reviewer`, normative spec alignment to `stria:spec-reviewer`.

## Build and test checks

- `stria_core` is a static library linked by both `stria` and `stria_tests`. `stria_tests` depends on `stria` and receives `STRIA_SOURCE_DIR` and `STRIA_BIN_PATH`.
- `BUILD_TESTING` controls test compilation (default `OFF`, `ON` in presets). Manual configures must pass `-DBUILD_TESTING=ON`.
- Compiler warnings are `-Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wno-sign-conversion` on GCC and Clang.
- Every `.cpp`, `.h`, `.stria`, `.toml`, `.md` and `.yml` file that supports comments must start with `SPDX-FileCopyrightText: 2026 Phosphor Works Team` and `SPDX-License-Identifier: GPL-3.0-or-later` (or `CC0-1.0` for configuration). Commentless JSON files are licensed in `REUSE.toml`.
- Keep all prose in ASD-STE100 controlled English (`workspace/claude/writing-and-docs.md`), with no CRT themes and no plans or status reports in repository docs.
