---
id: sigwaitinfo-needs-the-signal-blocked-in-every-thread
title: sigwaitinfo waits forever when another thread of the process does not block the signal
repos: [all]
domains: [test, ci, tooling]
added: 2026-12-20
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The kernel can deliver a process signal, such as the SIGCHLD of a child that ended, to any thread that does not
block it. `signal.pthread_sigmask` blocks a signal in the calling thread only. If the signal comes before
`sigwaitinfo` starts, the kernel can give it to another thread. That thread ignores SIGCHLD by default, so the
signal is lost and the wait never ends.

In workspace#161, `test_the_guard_gets_each_line_before_the_step_that_it_guards` called `run()` of
`tools/run-slot` in the test process. A reader thread of the test did not block SIGCHLD. On the GitHub runner the
command ended before `run()` waited, and the Plugins job hung for 18 minutes. A delay of 0.5 s after the spawn
causes the same hang on a local machine.

- Block the waited signals in every thread. Block them before you start a thread, because a new thread gets the
  mask of the thread that starts it.
- A program with one thread, such as run-slot, does not have this problem. A test that runs such a program in a
  process with threads does.
- Give each test a time limit (`faulthandler.dump_traceback_later(LIMIT, exit=True)` in `setUp`), so a hang fails
  fast and prints the stack of each thread.
