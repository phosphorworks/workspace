---
id: ci-runs-as-root-without-usr
title: CI containers run tests as root, and the Nix sandbox has no /usr
repos: [all]
domains: [test, ci, nix]
added: 2026-11-24
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The Arch and Fedora jobs of CI run the suite as root in a container. The Nix jobs run it in the build sandbox as a
user that is not root. Only `/bin/sh` (BusyBox ash) has a fixed path there, and `/usr` does not exist. 59 Afterglow
tests failed there on `/bin/cat`, `PATH=/usr/bin:/bin`, a `$` prompt that no PS1 set, and `/usr` as a directory. A
test finds a program through `PATH` (`QStandardPaths::findExecutable`, or a helper such as Afterglow's
`MuxTest::programInPath`), and sets the PS1 that it waits for. A copy of a Phosphor header in `/usr/include` also hid
a library that a target did not link: only CI saw it.

Root also reads and writes a file whatever its mode. A test that takes the rights from a file or a folder, to make a
read or a save fail, then sees no failure. The tests in phosphor-config, phosphor-control and phosphor-rules skip when
`geteuid()` is 0, so the Arch and Fedora jobs do not cover these cases. Prefer a failure that root gets too, such as a
folder at the path of the file.
