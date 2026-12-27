<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# Stria build, test and documentation review notes

Read by `phosphor-works:build-reviewer` in addition to its general checks.

## Scope and hand-offs

- Covers `CMakeLists.txt`, `CMakePresets.json`, `cmake/StriaDependencies.cmake`, `REUSE.toml`, `LICENSES/`, `.github/workflows/ci.yml`, `.github/ci/arch-packages.txt`, `README.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `docs/**` and test target wiring in `tests/`.
- Route frontend logic to `stria:frontend-reviewer`, semantic analysis to `stria:sema-reviewer` and C11, native ELF, AArch64, SPIR-V or Wasm codegen to `stria:codegen-reviewer`. Route normative spec and stdlib completeness to `stria:spec-reviewer`.

## Build and test checks

- `stria_core` is a static library linked by `stria-bootstrap` and `stria_tests`. CMake builds `stria-bootstrap` from `src/` and self-hosted `build/stria` from `compiler/src/`. `stria_tests` receives `STRIA_SOURCE_DIR` and `STRIA_BIN_PATH`.
- `BUILD_TESTING` controls test compilation (default `OFF`, `ON` in presets). For manual configures, pass `-DBUILD_TESTING=ON`.
- Compiler warnings are `-Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wno-sign-conversion` on GCC and Clang.
- Reject `using namespace *Detail;` at file, namespace or anonymous-namespace scope in `src/*.cpp`. Single-batch unity builds (`-DCMAKE_UNITY_BUILD=ON -DCMAKE_UNITY_BUILD_BATCH_SIZE=0`) trigger helper name collisions such as `Parser`.
- Verify dual-compiler test coverage. Compiler changes test bootstrap C11, self-hosted C11 (`selfHost->native emit-c`) and native x86-64 (`selfHost->native build-native` with `PATH=""`).
- Check non-Linux CI test guards. Guard `ensureSelfHostNative()` and Linux x86-64 helpers under `#if defined(__linux__) && defined(__x86_64__)`, and keep portable helpers outside. After checking `has_value()`, use `selfHost->native` instead of `.gen2` (use `ensureSelfHostGen2()` for `.gen2`). Probe changed tests with `build/compile_commands.json` flags plus `-U__linux__ -U__x86_64__ -fsyntax-only -Werror`.
- Check CMake and Ninja depfile tests. Never backdate an output artifact mtime, because backdating makes Ninja distrust `.ninja_deps` and rebuild unconditionally. Leave output mtime intact. When `input_mtime <= output_mtime`, advance only the edited input mtime.
- Prefer `std/mem` with `with Alloc` for real leak and OOM tests rather than synthetic staging wrappers.
- Start every `.cpp`, `.h`, `.stria`, `.toml`, `.md` and `.yml` file with `SPDX-FileCopyrightText: 2026 Phosphor Works Team` and `SPDX-License-Identifier: GPL-3.0-or-later` (or `CC0-1.0` for configuration). License commentless JSON files in `REUSE.toml`.
- Keep all prose in ASD-STE100 controlled English. Avoid CRT themes, roadmap jargon, plans and status reports in repository docs.
