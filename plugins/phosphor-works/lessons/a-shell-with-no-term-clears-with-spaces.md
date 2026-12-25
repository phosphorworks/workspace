---
id: a-shell-with-no-term-clears-with-spaces
title: A test shell with no TERM clears its prompt line with spaces
repos: [Afterglow]
domains: [test, terminal]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The shell of Afterglow's mux tests has no `TERM`. Bash and zsh then know no sequence that clears a line, so at each
resize they write spaces for almost the full width. A pane of a user has `xterm-256color` and does not show this.
`ClosingAPaneOfASessionsWindowEndsOnlyItsProgram` failed now and then. A narrower screen wrapped the spaces into new
rows. A wider screen joined them with the output of the next command, and the shell then erased that output
(Afterglow#76).

When output disappears only in a mux test after a resize, run the same steps with `TERM=dumb` and with
`TERM=xterm-256color`. In this case the difference showed a real fault of the terminal, so the fix was in the terminal
and not in the test.
