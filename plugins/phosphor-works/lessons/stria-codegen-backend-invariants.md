---
id: stria-codegen-backend-invariants
title: Check C11, native ELF and Wasm32 emitter invariants across both Stria compilers
repos: [Stria]
domains: [codegen, compiler, test]
added: 2026-12-27
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

Stria emits C11, native x86-64 ELF, AArch64 and Wasm32 from both `src/` and `compiler/src/`. Each backend has
recurring invariants that break builds or corrupt memory when omitted.

### C11 backend

- Mark emitted `static` C helpers with `STRIA_MAYBE_UNUSED` so unused helpers compile cleanly under `-Werror`.
- Pair `_aligned_malloc` with `_aligned_free` on Windows UCRT. Never mix `_aligned_malloc` with plain `free`.
- Use `@extern("C", variadic_after = N)` for variadic C declarations on Darwin ARM64.

### Native x86-64 ELF and AArch64

- Skip unreachable `with Alloc` trampoline bindings when `reach_fns[...] == 0u8` so `x86_64.patch_labels` never sees unbound labels.
- Invalidate SROA, BCE and GVN state for address-taken bound locals.
- Preserve `sret[0]` error-tag zeroing on early returns such as `if cond { return }`.

### Wasm32 and Wasm64

- Enforce the `__stria_free` heap floor (`initialSp + 16`, above static data and shadow stack) in Wasm linear memory.
- In Wasm move and discard lowering, treat `Option.[OwnType].None` `FieldExpr` as a non-place sentinel.
- Drain tail-call argument temporary drops before emitting `return_call`.
- Use `~0usize` instead of `0xFFFF_FFFF_FFFF_FFFFusize` for 32-bit `usize` and `wasm32` safety.
