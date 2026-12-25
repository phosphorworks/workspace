---
id: a-short-qcoreapplication-ends-accessibility
title: A QCoreApplication before the real application removes the accessibility of Qt Quick
repos: [all]
domains: [cpp-qt, qml, accessibility]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

`main()` of Lambent and of the PlasmaZones daemon made a short `QCoreApplication` to answer `--help` and `--version`.
Its end cleared the accessibility factory of Qt Quick. Qt installs this factory one time, when the library loads, so
the real application had none. A screen reader found nothing in the window, the panels and the lock screen, and no log
told about it (Lambent#85, PlasmaZones#274).

Make only one application object in a process. Read the early options from `argv` without one. Make an early one only
to print an answer, when the process then ends. Test the same start as `main()`: make a Quick window after it and
check that its items are accessible.
