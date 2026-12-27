---
id: non-linux-test-guards-must-match-platform-helpers
title: Guard Linux x86-64 test helpers consistently and check with -U__linux__ -U__x86_64__
repos: [Stria]
domains: [test, ci, cpp-qt]
added: 2026-12-27
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

Unguarded calls to `ensureSelfHostNative()` or Linux x86-64 helpers break macOS, FreeBSD and Windows CI builds.
Placing portable helpers inside the same guard breaks non-Linux tests that call them. On the fast path of
`ensureSelfHostNative()`, `.gen2` is empty, while `ensureSelfHostGen2()` builds `.gen2` explicitly.

Guard `ensureSelfHostNative()` and every Linux x86-64 helper under `#if defined(__linux__) && defined(__x86_64__)`.
Keep portable test helpers outside that guard. After checking `has_value()`, use `selfHost->native` instead of
`.gen2`. Probe changed tests using their `build/compile_commands.json` flags (including `-DSTRIA_*` and
`-Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wno-sign-conversion`) plus `-U__linux__ -U__x86_64__ -fsyntax-only -Werror`.
