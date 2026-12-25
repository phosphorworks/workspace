---
id: fail-on-warning-needs-a-pattern
title: QTest::failOnWarning() without a pattern fails on warnings of the Nix sandbox
repos: [all]
domains: [test, ci, nix, cpp-qt]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

`aTreeWithTheOldPathsLoads` of Lambent passed on the developer machine, and both Nix jobs failed (Lambent#74). The
test called `QTest::failOnWarning()` for each warning of the process. The Nix sandbox has no `XDG_RUNTIME_DIR`, and
`QStandardPaths` gives a warning about that.

Give `failOnWarning` a `QRegularExpression` for the warnings that the test is about. To reproduce the failure, run the
test program with `env -u XDG_RUNTIME_DIR`. Then break the tested data one time and see that the pattern still finds
the fault.
