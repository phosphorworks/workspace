---
name: verify-e2e
description: "Verify Stria end-to-end compilation and generated ISO C11 output under strict GCC and Clang warnings and ASan/UBSan. Use when: verify codegen, test examples, check emitted C11, check runtime behavior."
---

<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Verify Stria end-to-end

Passing unit tests do not guarantee warning-free C11 across compilers or UB-free runtime behavior. Run this check whenever `src/EmitC.cpp`, `src/Sema.cpp`, `src/ModuleGraph.cpp` or `examples/` changes.

## Procedure

From a worktree under `../.worktrees/<set>/Stria`, use `../../../workspace/tools/run-slot` (or `../workspace/tools/run-slot` from the main checkout).

1. Build `stria` through `run-slot`:
   ```sh
   ../../../workspace/tools/run-slot cmake --build --preset dev -j12
   ```
2. Check every example with structured JSON diagnostics:
   ```sh
   ./build/stria check --json examples/hello.stria examples/particles.stria examples/state_machine.stria examples/project
   ```
3. Run every example end-to-end through `run-slot`:
   ```sh
   ../../../workspace/tools/run-slot bash -c '
   set -euo pipefail
   ./build/stria run examples/hello.stria
   ./build/stria run examples/particles.stria
   ./build/stria run examples/state_machine.stria
   ./build/stria run examples/project
   '
   ```
4. Emit ISO C11 and verify strict GCC and Clang sanitizer builds through `run-slot`:
   ```sh
   ../../../workspace/tools/run-slot bash -c '
   set -euo pipefail
   tmpdir=$(mktemp -d)
   trap '\''rm -rf "$tmpdir"'\'' EXIT
   for ex in examples/hello.stria examples/particles.stria examples/state_machine.stria examples/project; do
       ./build/stria emit-c "$ex" -o "$tmpdir/out.c"
       gcc -std=c11 -Wall -Wextra -Wpedantic -Werror -fsanitize=address,undefined -O1 "$tmpdir/out.c" -o "$tmpdir/out_gcc" -lm
       "$tmpdir/out_gcc"
       clang -std=c11 -Wall -Wextra -Wpedantic -Werror -fsanitize=address,undefined -O1 "$tmpdir/out.c" -o "$tmpdir/out_clang" -lm
       "$tmpdir/out_clang"
   done
   '
   ```

## What must hold

- Zero warnings under both GCC and Clang `-std=c11 -Wall -Wextra -Wpedantic -Werror`.
- Zero ASan leaks, use-after-free, buffer overflows or UBSan diagnostics at runtime.
- `stria check --json` returns valid JSON with `"ok": true` and `"diagnostics": []` on clean inputs.
