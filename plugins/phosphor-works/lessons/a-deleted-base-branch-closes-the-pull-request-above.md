---
id: a-deleted-base-branch-closes-the-pull-request-above
title: gh pr merge --delete-branch can close the pull request that has the branch as its base
repos: [all]
domains: [ci, git]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

GitHub closed phosphor-components#126 without a merge when the branch of phosphor-components#125, its base, was
deleted. Lambent#73 and Afterglow#18 closed in the same way. An explicit delete, as `gh pr merge --delete-branch`
makes it, is the probable cause.

When GitHub deletes a merged branch by itself, it sets the base of the other pull request to the base of the merged
one. The GitHub page "Merging a pull request" describes this. workspace#219 and Phosphor#149 stayed open in this
way.

`tools/pr-wait --merge` leaves the delete to GitHub when an open pull request outside the stack has the branch as its
base. It then reads that pull request again, and prints the commands for a repair when it is closed. For a merge by
hand, leave `--delete-branch` out. To repair a closed one, restore the branch, reopen the pull request, then set its
base with `gh pr edit N --base main`.
