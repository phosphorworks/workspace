---
id: dbus-run-session-hides-the-signal-of-a-crash
title: Under dbus-run-session, CTest shows a crash as ***Failed with no signal
repos: [all]
domains: [test, ci]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The test isolation starts tests through `dbus-run-session`, which turns a signal of the test into an exit code. CTest
then shows `***Failed` and not `SEGFAULT` or `Subprocess aborted`. `test_desktop_appearance_exit` failed after its
last line of output, and the log showed no reason. A crash at the exit is the probable cause
(phosphor-components#118).

When a test fails with no failed check in its output, treat it as a crash. Look for a core with `coredumpctl`, or run
the test program without the launcher and with a private environment.
