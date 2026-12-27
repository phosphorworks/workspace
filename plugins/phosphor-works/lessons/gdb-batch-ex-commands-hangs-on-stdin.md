---
id: gdb-batch-ex-commands-hangs-on-stdin
title: gdb -batch with -ex "commands" hangs waiting on stdin
repos: [all]
domains: [debug, test]
added: 2026-12-27
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

Passing `-ex "commands"` to `gdb -batch` tells GDB to read the breakpoint command block from interactive `stdin`.
GDB does not consume later `-ex` arguments as the body of `commands`. In a non-interactive shell, the command
blocks forever until the caller kills it.

Write any `commands ... end` block to a temporary `.gdb` file in the session scratchpad. Run `gdb -batch` with
`-x <file>` instead of `-ex "commands"`.
