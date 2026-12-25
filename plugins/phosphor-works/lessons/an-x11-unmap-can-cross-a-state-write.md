---
id: an-x11-unmap-can-cross-a-state-write
title: An X11 client can unmap and write _NET_WM_STATE while the window manager writes it
repos: [Phosphor]
domains: [xwayland, test]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

A client can unmap its window and write `_NET_WM_STATE` for the next map at once. A window manager that writes the
property before it reads the unmap replaces the states of the client, and the window comes back not maximized. Before
such a write, Phosphor now reads the events that have arrived. It does not wait for the server, because a client that
holds the server would then stop the compositor. A small gap stays, and only a wait could close it (Phosphor#163).

A test of these states must thus wait until the writes of the window manager are out before it unmaps.
`statesOfAnX11WindowFollowTheUserAndTheClient` did not, and 863 of 14194 runs failed under load. It now changes the
title and waits until the window manager has read it. `XGrabServer` in the client does not hold the window manager
back. One row of `stateOfRealX11WindowThatMapsAgain` relied on it, and 2418 of 16871 runs failed. Now the client
queues harmless events before the map. The window manager handles a limited number of events in one round, so it
reaches the map later. Give a loop that asks the server a time limit, not a number of tries (Phosphor#167).
