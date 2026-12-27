---
id: stria-dual-compiler-sema-and-escape-parity
title: Keep Stria bootstrap and self-hosted sema in lockstep across generics and escapes
repos: [Stria]
domains: [sema, compiler, test]
added: 2026-12-27
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

Stria ships both the C++23 bootstrap compiler (`src/`) and the self-hosted compiler (`compiler/src/`). A semantic
fix applied to only one tree creates silent divergence across self-host builds. Generic calls and indirect borrows
are common drift sites.

Apply every language and semantic fix to both `src/` and `compiler/src/`. Check generic call paths such as
`checkGenericFnCall` whenever direct call checks change. Verify region-escape rules across `containsHeapAlloc`,
`view mut`, `WeakLock` and closure origin-depth laundering. Test every compiler change across bootstrap C11,
self-hosted C11 (`selfHost->native emit-c`) and native x86-64 (`selfHost->native build-native` with `PATH=""`).
