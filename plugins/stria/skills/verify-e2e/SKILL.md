---
name: verify-e2e
description: "Verify Stria end-to-end compilation across bootstrap C11, self-hosted C11 and self-hosted native x86-64 (PATH=\"\") under strict GCC and Clang warnings and ASan/UBSan. Use when: verify codegen, test examples, check emitted C11, check native build, check runtime behavior."
---

<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Verify Stria end-to-end

Unit tests alone do not prove dual-compiler parity, strict C11 conformance across compilers or zero-toolchain native builds. Run this check whenever `src/`, `compiler/src/`, `std/` or `examples/` changes.

## Procedure

From a worktree under `../.worktrees/<set>/Stria`, use `../../../workspace/tools/run-slot`. From the main checkout, use `../workspace/tools/run-slot`.

1. Build `stria-bootstrap` and self-hosted `build/stria` through `run-slot`:
   ```sh
   ../../../workspace/tools/run-slot cmake --build --preset dev -j12
   ```
2. Check every example with structured JSON diagnostics:
   ```sh
   ./build/stria check --json examples/hello.stria examples/particles.stria examples/state_machine.stria examples/project
   ```
3. Run every example end to end through `run-slot`:
   ```sh
   ../../../workspace/tools/run-slot bash -c '
   set -euo pipefail
   ./build/stria run examples/hello.stria
   ./build/stria run examples/particles.stria
   ./build/stria run examples/state_machine.stria
   ./build/stria run examples/project
   '
   ```
4. Emit C11 from `stria-bootstrap` and `build/stria`, then build and run under GCC and Clang sanitizers:
   ```sh
   ../../../workspace/tools/run-slot bash -c '
   set -euo pipefail
   tmpdir=$(mktemp -d)
   trap '\''rm -rf "$tmpdir"'\'' EXIT
   for compiler in ./build/stria-bootstrap ./build/stria; do
       for ex in examples/hello.stria examples/particles.stria examples/state_machine.stria examples/project; do
           "$compiler" emit-c "$ex" -o "$tmpdir/out.c"
           gcc -std=c11 -Wall -Wextra -Wpedantic -Werror -fsanitize=address,undefined -O1 "$tmpdir/out.c" -o "$tmpdir/out_gcc" -lm
           "$tmpdir/out_gcc"
           clang -std=c11 -Wall -Wextra -Wpedantic -Werror -fsanitize=address,undefined -O1 "$tmpdir/out.c" -o "$tmpdir/out_clang" -lm
           "$tmpdir/out_clang"
       done
   done
   '
   ```
5. On Linux x86-64, verify self-hosted native emission with an empty `PATH` so it invokes zero external tools:
   ```sh
   ../../../workspace/tools/run-slot bash -c '
   set -euo pipefail
   tmpdir=$(mktemp -d)
   trap '\''rm -rf "$tmpdir"'\'' EXIT
   for ex in examples/hello.stria examples/particles.stria examples/state_machine.stria examples/project; do
       PATH="" ./build/stria build-native "$ex" -o "$tmpdir/out_native"
       "$tmpdir/out_native"
   done
   '
   ```

## What must hold

- Both bootstrap (`stria-bootstrap emit-c`) and self-hosted (`build/stria emit-c`) C11 outputs compile with zero warnings under GCC and Clang `-std=c11 -Wall -Wextra -Wpedantic -Werror`.
- Zero ASan leaks, use-after-free errors, buffer overflows or UBSan diagnostics occur at runtime.
- On Linux x86-64, `PATH="" ./build/stria build-native` produces a working static native binary matching the C11 output.
- In C++ tests, guard `ensureSelfHostNative()` under `#if defined(__linux__) && defined(__x86_64__)` and use `selfHost->native` after checking `has_value()`.
- `stria check --json` returns valid JSON with `"ok": true` and `"diagnostics": []` on clean inputs.
