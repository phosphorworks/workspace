---
id: text-widths-depend-on-the-fonts-of-the-machine
title: A text width depends on the fonts and the hinting of the machine
repos: [all]
domains: [test, qml, ci]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

A test of phosphor-shell-dashboard (`tst_shortcuts.qml`) expected that a key at 12 px is wider than at 11 px. In the
Nix sandbox, the mono font has full hinting, and both sizes have a cell of 7 px (phosphor-shell-libs commit 7ade4df0).
Labels that fit in one font were also cut in a wider one (phosphor-components commit 0ea5ac8).

Do not compare a text width with a fixed number. One more pixel of font size does not always give a wider text.
Compare with a width that the test measures in the same font (`implicitWidth`, `TextMetrics`). Accept equal widths for
sizes that are close. Check a layout with a wide font too.
