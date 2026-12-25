---
id: add-the-wayland-listener-directly-after-the-bind
title: libwayland discards the events of an object that has no listener
repos: [all]
domains: [wayland]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The integration of phosphor-wayland bound `zwlr_foreign_toplevel_manager_v1` when Qt started, and the manager added
its listener later. The compositor sends the open windows directly after the bind. libwayland discards events of a
proxy without a listener, so a shell that started again did not know the windows that were open (phosphor-libs#127).

In the registry handler, only note the name and the version of such a global. Bind it where the listener is ready, and
add the listener directly after the bind, before the next dispatch. Give each user of the global an object of its own.
Test with a server that has objects before the client starts. A test that opens a window later does not find the
fault.
