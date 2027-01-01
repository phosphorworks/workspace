---
id: stria-dogfood-std-modules
title: Dogfood Stria std modules unless a hot path needs a specialized layout
repos: [Stria]
domains: [compiler, stdlib, design]
added: 2026-12-27
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

Re-implementing maps, pools, parsers or regexes in `compiler/src/`, CLI tools or sibling `std/` modules duplicates
bugs and leaves `std/` untested.

Use Stria's `std` modules by default across the self-hosted compiler, CLI tools and sibling `std/` libraries. Use
`std/collections/stable_vec` for grow-only pools, and use `StrMap.with_seed(0u64)` and `U64Map.with_seed(0u64)` for
deterministic compiler maps. Use `std/regex` for CLI and query matching, and use `std/mem` with `with Alloc` for
real leak and OOM tests. Reuse `std/hash`, `std/json`, `std/encoding/toml` and `std/compress` instead of local copies.

Bypass `std` only when a hot compiler or low-level path needs a specialized layout for measured speed, memory or
determinism. Examples include contiguous `Vec[u8]` buffers for borrowed `Str` views and flat SoA tables in hot
codegen loops. Document the reason in a short comment at the bypass site.
