---
id: make-a-whole-package-global-not-one-target
title: IMPORTED_GLOBAL on one target of a package breaks the next find_package of it
repos: [all]
domains: [build, cmake]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

phosphor-design found `PhosphorIpc` in its own directory and made only `PhosphorIpc::PhosphorIpc` global. A
`find_package(PhosphorIpc)` in another directory then saw one target of the export set and failed: `Some (but not all)
targets in this export set were already defined`. The fault shows only with an installed phosphor-libs, not in a build
from source (phosphor-components#118).

Use `find_package(X CONFIG REQUIRED GLOBAL)`, which makes each target of the package global. It needs CMake 3.24. Test
it with a project that adds the library and finds the same package in another directory. `tests/static-qml-install` of
phosphor-components does this.
