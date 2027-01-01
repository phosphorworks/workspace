<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# Stria C++23 and compiler review notes

Read by `phosphor-works:cpp-qt-reviewer` in addition to its general checks.

## Architecture and constraints

- **No Qt**: `stria_core` and `stria-bootstrap` use standard C++23 plus POSIX (`posix_spawnp`, `mkdtemp`, `waitpid`). `stria_tests` also uses `poll`. Never flag missing Qt idioms (`Q_EMIT`, `QStringLiteral`, `QObject`).
- **Dual-compiler parity**: Every compiler feature or bug fix updates both `src/` (C++23 bootstrap) and `compiler/src/` (self-hosted Stria). Tests verify bootstrap C11, self-hosted C11 (`selfHost->native emit-c`) and native x86-64 (`selfHost->native build-native` with `PATH=""`).
- **Flat SoA data structures**: `AstPool`, `TypePool`, `StringPool` and `SemaResult` store parallel arrays indexed by `uint32_t` handles (`0` is invalid). Avoid per-node heap allocations and recursive owning AST pointers.
- **Unity build hygiene**: CI tests with `-DCMAKE_UNITY_BUILD=ON -DCMAKE_UNITY_BUILD_BATCH_SIZE=0`. Do not write `using namespace *Detail;` at file, namespace or anonymous-namespace scope in `src/*.cpp`. Keep `*Detail` inside `namespace { ... }` and qualify helper names explicitly.
- **POSIX process safety**: Reject `pgid <= 1` before calling `killpg(pgid, sig)`. Guarding only `pgid <= 0` lets `pgid == 1` call `kill(-1, sig)` and signal every user process.
- **Complete standard library modules**: Ship complete `std/` modules covering every standard variant of an algorithm or a complete OS subsystem lifecycle. Never ship partial subsets.
- **Dogfood `std` modules**: Use Stria's `std` modules by default across `compiler/src/`, CLI tools and sibling `std/` libraries. Prefer `std/collections/stable_vec`, `StrMap.with_seed(0u64)`, `U64Map.with_seed(0u64)`, `std/regex`, `std/mem` with `with Alloc`, `std/hash`, `std/json`, `std/encoding/toml` and `std/compress`. Bypass `std` only when a hot compiler or low-level path needs a specialized layout for measured speed, memory or determinism. Examples include contiguous `Vec[u8]` buffers for borrowed `Str` views and flat SoA tables in hot codegen loops. Document the reason in a comment.

## Portability and ABI checks

- **32-bit `usize` and `wasm32` safety**: Use `~0usize` instead of `0xFFFF_FFFF_FFFF_FFFFusize`, and keep shifts within 32-bit `usize` width.
- **C11 Windows UCRT alignment**: Pair `_aligned_malloc` with `_aligned_free`. Never free `_aligned_malloc` memory with plain `free`.
- **C11 Darwin ARM64 variadics**: Require `@extern("C", variadic_after = N)` on variadic C declarations so lowering matches Apple ARM64 ABI.
- **Non-Linux test guards**: Guard `ensureSelfHostNative()` and Linux x86-64 helpers under `#if defined(__linux__) && defined(__x86_64__)`. Keep portable helpers outside that guard. After checking `has_value()`, use `selfHost->native` because `.gen2` is empty on the fast path (use `ensureSelfHostGen2()` for `.gen2`).

## Known past-bug shapes

- **Region-escape and closure laundering**: Check generic call paths (`checkGenericFnCall`) alongside direct calls. Trace `containsHeapAlloc`, `view mut`, `WeakLock` and closure origin-depth laundering so region-bound values never escape.
- **Native x86-64 ELF and AArch64 traps**: Skip unreachable `with Alloc` trampoline bindings when `reach_fns[...] == 0u8` so `x86_64.patch_labels` never sees unbound labels. Invalidate SROA, BCE and GVN state for address-taken bound locals. Preserve `sret[0]` error-tag zeroing on early returns (`if cond { return }`).
- **Wasm32 and Wasm64 traps**: Enforce the `__stria_free` heap floor (`initialSp + 16`, above static data and shadow stack) in linear memory. Treat `Option.[OwnType].None` `FieldExpr` as a non-place sentinel in Wasm move and discard lowering. Drain tail-call argument temporary drops before emitting `return_call`.
- **String-interner lifetimes**: C++ `StringPool` stores bytes in a chunked, pointer-stable `ByteSlabArena m_arena`. Guard against `std::string_view` outliving `StringPool` move or destruction, and never hold references into `m_ptrs` or `m_lens` across `intern()`. In `compiler/src/frontend/intern.stria`, never hold borrowed slices into `StringInterner.data` across interning calls.
- **Shared `DiagSink::hasErrors()` across CLI files**: Check only errors added since `errsBefore`, not global `hasErrors()`.
- **Sema and EmitC evaluation order drift**: `AssignStmt` evaluates the LHS place address before the RHS in both `Sema.cpp` and `EmitC.cpp`. Track mutated locals across both sides (`m_mutatedTrackers`).
- **Affine and drop leaks before divergence**: Place owning temporaries in a cleanup scope before any diverging operand (`Never`). Check `CallExpr`, `StructLitExpr`, `ArrayExpr` and `TargetKind::EnumVariant` calls.
- **C11 static initializers and unused warnings**: Inline referenced `const` initializers with a cycle guard in `EmitC.cpp`. Emit `extern` prototypes before `stria_m<modId>_...` definitions, and mark emitted `static` C helpers with `STRIA_MAYBE_UNUSED`.
