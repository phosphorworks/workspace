---
name: add-feature
description: "Checklist for implementing a Stria language, compiler or standard library feature across both bootstrap and self-hosted pipelines (Lexer, AST, Parser, Types, Sema, C11, native ELF, AArch64, SPIR-V, Wasm32, std, tests, examples and docs). Use when: add syntax, add type, add operator, extend compiler, add stdlib module."
---

<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Add a Stria feature

Implement every feature in both the C++23 bootstrap compiler (`src/`) and the self-hosted compiler (`compiler/src/`). Avoid workarounds and partial stubs.

## Pipeline steps

| Area | Files | Requirements |
| --- | --- | --- |
| Spec | `docs/SPEC.llm.md`, `docs/DESIGN.md` | Read the normative rule and architecture before writing code. |
| Lexer | `src/Lexer.{h,cpp}`, `compiler/src/frontend/token.stria`, `compiler/src/frontend/lexer.stria` | If the feature needs new tokens, add them in both compilers and update token tables. |
| AST | `src/Ast.{h,cpp}`, `compiler/src/frontend/ast.stria` | Reuse flat SoA columns (`a`, `b`, `c`, `d`, `flags`, `names`, `listPool`) with `0 == kInvalidNode`, and update dumpers. |
| Parser | `src/Parser.{h,cpp}`, `compiler/src/frontend/parser.stria` | Keep strict LL(2) parsing, advance position in every recovery loop and enforce precedence families. |
| Types | `src/Types.{h,cpp}`, `compiler/src/frontend/types.stria` | Intern new types in `TypePool`, update drop, plain and format queries, and keep flat flags accurate. |
| Sema | `src/Sema.{h,cpp}`, `src/EscapeAnalysis.h`, `compiler/src/sema/*.stria`, `compiler/src/frontend/escape.stria` | Check types, visibility, ownership, region escape, closure origin-depth, aliasing, moves, `checkGenericFnCall`, `kNeverType` and cycles. |
| Codegen | `src/EmitC.{h,cpp}`, `src/EmitNative.{h,cpp}`, `src/EmitAarch64.{h,cpp}`, `src/EmitWasm32.{h,cpp}`, `src/SpirvEmit.{h,cpp}`, `compiler/src/ir/rvsdg/*.stria`, `compiler/src/ir/lir/*.stria`, `compiler/src/backend/c/*.stria`, `compiler/src/backend/native/*.stria`, `compiler/src/backend/wasm32.stria`, `compiler/src/backend/spirv.stria` | Lower C11 (`STRIA_MAYBE_UNUSED`), native ELF (`sret[0]`, SROA/BCE/GVN, `reach_fns`), AArch64 and Wasm (`__stria_free`, `return_call`). |
| Standard library | `std/` | Ship complete modules covering every standard variant of an algorithm or a complete OS subsystem lifecycle. |
| Tests | `tests/` | Test bootstrap C11, self-hosted C11 (`selfHost->native emit-c`) and native x86-64 (`PATH=""`). Use `std/mem` with `with Alloc`. |
| Docs | `examples/`, `README.md`, `CLAUDE.md`, `docs/` | Update examples and ASD-STE100 docs when user-visible behavior changes. |

## Design and portability rules

- Dogfood Stria's `std` modules across `compiler/src/`, CLI tools and sibling `std/` libraries.
- Prefer `std/collections/stable_vec`, `StrMap.with_seed(0u64)`, `U64Map.with_seed(0u64)`, `std/regex`, `std/mem` with `with Alloc`, `std/hash`, `std/json`, `std/encoding/toml` and `std/compress`.
- Bypass `std` only when a hot compiler or low-level path needs a specialized layout for measured speed, memory or determinism. Examples include contiguous `Vec[u8]` buffers for borrowed `Str` views and flat SoA tables in hot codegen loops. Document the reason in a comment.
- Keep 32-bit `usize` and `wasm32` literals and shifts safe. Use `~0usize` instead of `0xFFFF_FFFF_FFFF_FFFFusize`.
- Pair `_aligned_malloc` with `_aligned_free` on Windows UCRT.
- Use `@extern("C", variadic_after = N)` for variadic C functions on Darwin ARM64.
- Guard `ensureSelfHostNative()` and Linux x86-64 helpers under `#if defined(__linux__) && defined(__x86_64__)`. Keep portable helpers outside that guard.
- After checking `has_value()`, use `selfHost->native` because `.gen2` is empty on `ensureSelfHostNative()`'s fast path (use `ensureSelfHostGen2()` for `.gen2`).
- Guard every `killpg(pgid, sig)` call with `pgid <= 1` so `pgid == 1` never calls `kill(-1, sig)`.

## Before opening a pull request

1. Format all modified C++ files with `clang-format`.
2. Run the `stria:build` and `stria:verify-e2e` suites through `run-slot`.
3. Probe changed test files using their `build/compile_commands.json` flags plus `-U__linux__ -U__x86_64__ -fsyntax-only -Werror`.
4. Run the owning specialist reviewers (`stria:frontend-reviewer`, `stria:sema-reviewer`, `stria:codegen-reviewer`, `stria:spec-reviewer`, `phosphor-works:build-reviewer`, `phosphor-works:cpp-qt-reviewer`) in parallel.
5. Fix every real finding and re-run reviewers until clean.
