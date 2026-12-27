---
id: unity-build-using-namespace-detail-collides
title: Do not put using namespace <Detail> in a source file compiled in a unity build
repos: [all]
domains: [build, cpp-qt, ci]
added: 2026-12-27
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

A `using namespace <File>Detail;` directive at file or namespace scope pulls helper types into the enclosing
namespace of a unity translation unit. If another file in that batch defines a same-name helper (such as
`Parser`) in an anonymous namespace, name lookup fails as ambiguous. A non-unity dev build compiles each file
separately, so this failure appears only in unity CI jobs.

Do not write `using namespace *Detail;` at file, namespace or anonymous-namespace scope. Keep `*Detail` inside an
anonymous `namespace { ... }` and qualify helper names explicitly. Verify combined translation units with
`-DCMAKE_UNITY_BUILD=ON -DCMAKE_UNITY_BUILD_BATCH_SIZE=0` or a `-fsyntax-only` probe. Still run a non-unity Clang
build (`-DCMAKE_UNITY_BUILD=OFF`) to catch `-Wunused-*` warnings.
