---
id: a-window-id-of-a-session-is-no-key-for-a-file
title: A window ID that counts from 1 in each session matches a wrong window after a restart
repos: [Phosphor, phosphor-engine-libs]
domains: [cpp-qt, session, placement]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

Phosphor numbers its windows from 1 in each session (`phosphor-view-1`, from `m_nextStableViewId`). The placement
engine saves places by window ID and looks for the ID first. After a restart, the first window can thus take the place
of the first window of the last session. This also happens when it belongs to another application (Phosphor#168 names
this limit).

An ID that is a key in a saved file must not come back in a later session. Give it a random part of the session, or
drop the old IDs at the load and match by application. Test with two sessions on the same files, where the first
window of the second session belongs to another application.
