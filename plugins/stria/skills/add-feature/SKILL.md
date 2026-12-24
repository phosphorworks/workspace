---
name: add-feature
description: "Checklist for implementing a Stria language feature cleanly across the Stage 0 compiler pipeline (Lexer, AST, Parser, Types, Sema, EmitC, tests, examples and docs). Use when: add syntax, implement milestone feature, add type, add operator, extend compiler."
---

<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Add a Stria language feature

Implement every feature end to end across the compiler pipeline without workarounds or partial stubs.

## Pipeline stages

| Stage | Files | Requirements |
| --- | --- | --- |
| Spec | `docs/SPEC.llm.md`, `docs/DESIGN.md` | Read the normative rule and compiler architecture before writing code. |
| Lexer | `src/Lexer.{h,cpp}` | If the feature needs new tokens, add them to `TokenKind` and update `tokenKindName`. |
| AST | `src/Ast.{h,cpp}` | Reuse flat SoA columns (`a`, `b`, `c`, `d`, `flags`, `names`, `listPool`) with `0 == kInvalidNode`, and update `dumpAst`. |
| Parser | `src/Parser.{h,cpp}` | Keep strict LL(2) parsing without backtracking, advance `m_pos` in every recovery loop, and enforce precedence families. |
| Types | `src/Types.{h,cpp}` | Intern new types in `TypePool`, update `TypePool::needsDrop`/`isPlain`/`format`, and update `StructInfo::isFlat`/`EnumInfo::isFlat` when applicable. |
| Sema | `src/Sema.{h,cpp}` | Check types, visibility, ownership, aliasing, moves, `kNeverType` divergence and cycles. Populate `nodeTypes`, `nodeTargetKinds` and `nodeTargets`. |
| Codegen | `src/EmitC.{h,cpp}` | Lower to strict ISO C11 (`-Wall -Wextra -Wpedantic -Werror`) with strict eval order, LIFO cleanup scopes and `stria_m<modId>_` mangling. |
| Tests | `tests/` | Add positive unit tests, negative diagnostic code assertions and end-to-end `stria run` tests. |
| Docs | `examples/`, `README.md`, `CLAUDE.md`, `docs/` | Update examples and ASD-STE100 docs when user-visible behavior changes. |

## Before opening a pull request

1. Format all modified C++ files with `clang-format`.
2. Run the `stria:build` and `stria:verify-e2e` suites through `run-slot`.
3. Run the owning specialist reviewers (`stria:frontend-reviewer`, `stria:sema-reviewer`, `stria:codegen-reviewer`, `stria:spec-reviewer`, `phosphor-works:build-reviewer`) in parallel.
4. Fix every real finding and re-run reviewers until clean.
