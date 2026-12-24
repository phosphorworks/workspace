<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# Stria C++20 review notes

Read by `phosphor-works:cpp-qt-reviewer` in addition to its general checks.

## Architecture and constraints

- **No Qt**: Stage 0 `stria_core` and `stria` use standard C++20 plus POSIX (`posix_spawnp`, `mkdtemp`, `waitpid`). `stria_tests` also uses `poll`. Never flag missing Qt idioms (`Q_EMIT`, `QStringLiteral`, `QObject`).
- **Flat SoA data structures**: `AstPool`, `TypePool`, `StringPool` and `SemaResult` store parallel arrays indexed by `uint32_t` handles (`0` is invalid). No per-node heap allocations or recursive owning AST pointers.
- **Unity build hygiene**: CI tests with `-DCMAKE_UNITY_BUILD=ON`. Keep file-local helpers in anonymous namespaces with non-colliding names across translation units.

## Known past-bug shapes

- **Dangling `std::string_view` into `StringPool`**: `StringPool::intern()` can reallocate `m_strings`, invalidating any `string_view` returned by `view()`. Copy to `std::string` before any `intern()` or recursive lex/parse call (`ModuleGraph.cpp`).
- **Shared `DiagSink::hasErrors()` across multiple CLI files**: Per-input helpers must check only errors added since `errsBefore`, not global `hasErrors()`. Otherwise `stria check file1.stria file2.stria` hides errors in later files.
- **Sema/EmitC evaluation order drift**: `AssignStmt` must evaluate LHS place address before RHS in both `Sema.cpp` and `EmitC.cpp`, and track mutated locals across both sides (`m_mutatedTrackers`).
- **Affine/drop leaks before divergence**: Owning temporaries created before a diverging operand (`Never`) in `CallExpr`, `StructLitExpr`, `ArrayExpr` or `TargetKind::EnumVariant` calls must sit in a temporary cleanup scope.
- **C11 §6.6 static initializers and unused-symbol warnings**: Inline referenced `const` initializers with a cycle guard in `EmitC.cpp`. Emit `extern` declarations before definitions for mangled `stria_m<modId>_...` functions and constants so unused library exports pass strict GCC and Clang warnings.
