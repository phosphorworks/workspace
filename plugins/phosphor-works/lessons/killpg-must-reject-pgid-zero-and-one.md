---
id: killpg-must-reject-pgid-zero-and-one
title: Guard killpg against pgid <= 1 to avoid signaling every user process
repos: [all]
domains: [cpp-qt, test, posix]
added: 2026-12-27
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

On POSIX systems, `killpg(pgid, sig)` translates to `kill(-pgid, sig)`. Guarding only `pgid <= 0` allows
`pgid == 1`, which calls `kill(-1, sig)`. That call broadcasts the signal to every process owned by the current
user, terminating the desktop session and sibling agents.

Always reject `pgid <= 1` before calling `killpg(pgid, sig)`.
