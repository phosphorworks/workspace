---
id: push-a-shared-tag-to-every-repo-before-the-superbuild
title: A new shared tag or shared file fails the superbuild until every repository has it
repos: [workspace]
domains: [ci, sync]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The Superbuild workflow runs `tools/sync --check` on every repository. For a repository with a branch of the same name
as the pull request, it uses that branch, and for each other one main. While `v12` and the C++23 `.clang-format` moved
through the repositories, the superbuild of workspace#227 failed with 17 problems. 11 were `.clang-format: differs
from the shared copy`, and 6 were `uses the shared workflows or hooks at a ref other than v12`. That pull request had
changed neither. workspace#222, which set `v12`, passed only at its second attempt, with branches of the same name in
the other repositories.

A workspace pull request that changes `ref` or a file in `sync/` needs the other branches first. Push the branch of
the change set in every repository before you open it. Merge the others soon after it. When another workspace pull
request shows this drift, wait until the move is complete, then start its check again.
