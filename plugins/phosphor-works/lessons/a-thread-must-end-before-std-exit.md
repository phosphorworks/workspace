---
id: a-thread-must-end-before-std-exit
title: A thread that still runs during std::exit() crashes in the static objects of Qt
repos: [all]
domains: [cpp-qt, threads, test]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

A program can call `std::exit()` while the application object lives. The code that stops a thread at the end of the
application then never runs. The thread still works while the exit destroys the static objects of Qt. In
phosphor-components, the thread of `DesktopAppearanceSource` registered a meta type while the exit destroyed the
registry of the meta types. `test_desktop_appearance_exit` failed one time in CI, probably for this reason. Under
load, 1056 of 231376 runs crashed (phosphor-components#118).

Stop the thread in an exit handler (`std::atexit`) too. An exit destroys the newest static objects first, so make the
static objects that the thread uses before you register the handler. A child of `fork()` does not have the thread, so
the handler does nothing there. Do not test only for the crash, because it is rare. Test that the thread has ended
after the handler.
