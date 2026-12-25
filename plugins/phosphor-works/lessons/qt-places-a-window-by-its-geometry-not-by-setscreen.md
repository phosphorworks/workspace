---
id: qt-places-a-window-by-its-geometry-not-by-setscreen
title: Qt creates a window on the screen of its geometry, whatever setScreen() said
repos: [all]
domains: [cpp-qt, wayland]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

`QWindowPrivate::create()` selects the screen that holds the center of the geometry. A window without a position goes
to the screen at 0,0. With two monitors, both lock surfaces asked for the same output. The compositor then ended the
client for `duplicate_output` while the session was locked (phosphor-libs#121, phosphor-shell-libs#127).

Give a window for one screen the geometry of that screen before it is created or shown. A platform plugin takes the
output from the screen that the surface was given, not from `QWindow::screen()`. QML can set `visible` before
`screen`, so show the window only after all properties are set. Test with two screens, because one screen always
passes.
