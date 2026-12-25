---
id: a-signal-inside-a-loop-over-a-member-container
title: A signal inside a loop over a member container can free what the loop reads
repos: [all]
domains: [cpp-qt]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The autotile engine laid out each screen of `m_autotileScreens` in a loop, and the layout emits signals at once. A
slot that changed the set of the screens freed the memory that the loop read. A repeated test run found the crash. The
review of its fix then found the same fault in another loop of the class (phosphor-engine-libs#215).

Walk a copy (`const QSet<QString> screens = m_autotileScreens;`). In each round, check that the entry is still valid,
as `isAutotileScreen(screenId)` does. When one signal can tell of all changes, emit it after the loop. When you find
one such loop, search the class for the others. The body of such a loop emits, or calls a function that emits. Test it
with a slot that removes a screen from inside the signal.
