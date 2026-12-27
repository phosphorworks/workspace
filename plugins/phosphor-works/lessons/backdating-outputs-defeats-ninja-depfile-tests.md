---
id: backdating-outputs-defeats-ninja-depfile-tests
title: Backdating an output mtime hides broken Ninja depfiles in incremental tests
repos: [all]
domains: [test, build, cmake]
added: 2026-12-27
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

Ninja stores each output mtime inside `.ninja_deps` and compares it with disk before an incremental rebuild. If a
test backdates the output file, Ninja distrusts `.ninja_deps` and rebuilds unconditionally even with a broken
depfile.

Leave the output artifact mtime untouched in incremental Ninja tests. On coarse filesystems, when
`input_mtime <= output_mtime`, advance only the edited input mtime.
