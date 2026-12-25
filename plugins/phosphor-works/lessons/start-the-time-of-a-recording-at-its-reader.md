---
id: start-the-time-of-a-recording-at-its-reader
title: A recording that counts from the start of the script can end before its reader is there
repos: [Phosphor]
domains: [test, tools]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

`scripts/nested/record.sh` counted its seconds from its own start. On a loaded machine, ffmpeg opened the FIFO later
than that, and the stop found a recording with no reader. `test_phase3_nested` failed in CI, probably for this reason.
The recorder also counted the time before the reader, so a late reader first got many repeats of the first image
(Phosphor#135).

Start the time of a recording when the reader opens the stream. Give the wait for the reader a limit of its own. Stop
with an error when the reader ends before that. Test it with a reader that starts only when the test allows it.
