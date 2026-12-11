---
id: cmake-wraps-the-text-of-an-error
title: CMake wraps the text of a configure error, so a test that matches it must allow a line break at each space
repos: [phosphor-libs, phosphor-engine-libs, PlasmaZones, workspace]
domains: [test, cmake]
added: 2026-12-10
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

`message(FATAL_ERROR ...)` prints its text wrapped at about 80 columns, with two spaces of indent. A test that expects
a configure to fail with a message, through `PASS_REGULAR_EXPRESSION` or a `MATCHES` in a `cmake -P` driver, then
fails although the message is correct. Replace each space of the expected text with `[ \n]+`
(`string(REPLACE " " "[ \n]+" ...)`), or collapse the whitespace of the output before the match. A long path is not
broken, because CMake wraps only at a space.
