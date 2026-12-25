---
id: a-library-qml-type-hides-an-app-type
title: A new QML type of a library hides the type of the same name in the app
repos: [all]
domains: [qml, build]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

Phosphor.Design got the types `Scrim` and `ContextMenu`. Afterglow had files with these names beside `Chrome.qml`. The
types of an imported module come before the types of the directory of the file. So `Chrome.qml` took the types of the
library and did not load. The build did not fail, because the QML engine reports a wrong property only when it loads
the file (Afterglow#68).

When a pin move brings a library with new QML types, compare their names with the QML files of the app. Use the type
of the library, or give the file of the app a name of its own (`ChromeContextMenu.qml`). Keep a test that loads the
whole root file with the real imports and fails on each QML warning.
