---
id: a-destructor-must-not-wait-without-a-limit
title: A destructor that waits without a limit for a thread stops the whole shell
repos: [all]
domains: [cpp-qt, threads]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The close of the control center stopped the shell for 15 s and more. The destructor of `BrightnessHost` waited for its
DDC thread, and that thread was in `ddca_init2`, which waited for the system bus. `SystemStats` had the same fault
with a graphics driver that hangs (phosphor-shell-libs#104).

A thread that calls a driver, a bus or a library can hang, so the GUI thread never waits for it without a limit. Two
forms worked. In the first, one worker thread serves all hosts and lives until the process ends. A host posts its
requests with a queued call and gets the results by signals. In the second, the wait has a limit (500 ms in
`SystemStats`), and after it the thread stays alone and deletes itself. Test it with a fake that hangs, such as a read
from a FIFO with no writer. The test must fail with the old wait.
