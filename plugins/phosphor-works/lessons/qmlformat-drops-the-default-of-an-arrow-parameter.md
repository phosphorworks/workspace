---
id: qmlformat-drops-the-default-of-an-arrow-parameter
title: qmlformat removes the = of a default argument in an arrow function
repos: [all]
domains: [qml, build]
added: 2026-12-23
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

`qmlformat -i` of Qt 6.12.1 writes `(a, b = []) => a.concat(b)` as `(a, b []) => a.concat(b)`, and `(a = 1) => a` as
`a 1 => a`. It exits with 0 and prints nothing. The file was correct before, and then the module does not compile, with
a syntax error at a line that looks like a typing mistake (`Expected token`). The pre-commit hook runs `qmlformat -i` on
the staged files, so a commit can also get the broken line after a green build. A default in a `function` declaration or
in a `function` expression stays correct.

Do not give a parameter of an arrow function a default in QML. Use a `function`, or read the value in the body
(`(a, b) => a.concat(b ?? [])`). When a QML file fails to parse after a format or a commit, look at the diff of the
formatter first.
