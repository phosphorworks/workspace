---
id: a-push-after-the-merge-is-lost
title: A commit that comes after the merge of its pull request does not reach main
repos: [all]
domains: [ci, git, agents]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The commit for a review finding of phosphor-components#107 was pushed 16 minutes after the merge. The push gave no
error, because it created the deleted branch again. Main then did not link for a plugin that calls the functions of
`PhosphorDesign/Fonts.h`, until phosphor-components#109 brought the commit.

`tools/pr-wait --merge` prints the merged head commit in its last line. Compare it with your last commit. When your
commit came later, open a new pull request for it.
