<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# Stacked pull requests

This page explains how to manage chained pull requests in one phosphor-works repository with `gh stack`.

## Setup

A stack is a set of pull requests in one repository with chained bases. The base of each pull request is the branch
of the pull request below it. Use `gh stack`, the GitHub extension for stacks
([docs](https://docs.github.com/en/pull-requests/how-tos/stacked-pull-requests)).

1. Install the extension with `gh extension install github/gh-stack`.
2. Keep every branch of the stack in the same repository. A branch in a fork cannot join a stack.

## Commands

- Link pull requests from bottom to top with `GH_REPO=OWNER/REPO gh stack link A B C`. With numbers, it pushes
  nothing. Always pass `GH_REPO`, because `--repo` does not work.
- Inspect a stack with `gh api repos/OWNER/REPO/stacks/N`.
- To change the base of a stacked pull request, run `gh stack unstack N`, then `gh pr edit N --base BRANCH`, then
  link the stack again.

## Merging

- Merge from the bottom up only. Merging a pull request before the one below it lands it in that branch instead of
  `main`.
- When the bottom pull request merges, GitHub rebases the remaining pull requests on its server and sets the next
  base to `main`.
- `gh stack merge N` merges pull request N and every one below it in one operation. When one of them cannot merge,
  none merges. The command reads N first as the number of a stack, then as a pull request.
- Keep a pull request in its stack until the one below it is merged. Outside a stack, `gh pr merge --delete-branch` on
  the lower one can close it. `tools/pr-wait` does not delete such a branch.
