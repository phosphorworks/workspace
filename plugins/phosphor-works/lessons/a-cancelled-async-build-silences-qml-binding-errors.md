---
id: a-cancelled-async-build-silences-qml-binding-errors
title: A canceled asynchronous QML build can silence every later binding error
repos: [all]
domains: [qml, test]
added: 2026-12-05
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

In Qt 6.12.1, a binding that reads a control's deferred `background` or `contentItem` during an asynchronous build
adds 1 to the engine's count of creations in progress, and only `componentComplete` takes it off. When the build is
canceled first (an async Loader that goes inactive, or a delegate model that removes a row still being built), the
count never returns to 0. The engine then prints "There are still N items in the process of being created at engine
destruction", and while the count is above 0 it holds back every QML binding error, so a test that checks for
`.qml:N` warnings goes blind. org.kde.desktop controls make such reads (Button's `baselineOffset`, MenuItem's
`contentItem.y`). PlasmaZones' `test_menu_order` hit it. A test that rebuilds a component asynchronously finishes
each build (`asynchronous = false` forces completion) before it starts the next, keeps each build's model fixed, and
fails on the destruction message.
