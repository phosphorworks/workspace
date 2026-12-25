---
id: a-reload-must-know-its-own-save
title: A registry that takes its own save for an outside change makes every pointer stale
repos: [phosphor-engine-libs, phosphor-libs]
domains: [cpp-qt, config]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

`LayoutRegistry` watches its files. In memory, a new layout is the last one, but the files come in the order of their
IDs. When the two orders differed, the registry took its own save for a change from outside and built each layout
again. All pointers to a layout or a zone were stale, and a highlight was lost (phosphor-engine-libs commit 5b91b999).

Compare a reload with the memory by ID and content, not by order. Keep the objects that did not change. Test it with a
save of a new entry whose ID sorts before the others. The old pointers must be the same after the watcher ran.
