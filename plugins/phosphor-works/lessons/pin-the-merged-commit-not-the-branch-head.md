---
id: pin-the-merged-commit-not-the-branch-head
title: Pin the commit that the merge of a library made, not the head of its branch
repos: [all]
domains: [build, ci]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

A rebase merge gives each commit a new id. A pin that holds the old head of the library branch still downloads, and
the CI of the app stays green. PlasmaZones merged with such a pin of phosphor-engine-libs. Later, the superbuild
check of an unrelated workspace pull request failed, and it stayed blocked until the pin moved.

After the library merges, move the pin of the app to the commit on `main` (or on the release branch), also when the
trees are equal. Check it with `gh api repos/phosphorworks/LIBRARY/compare/main...COMMIT --jq .ahead_by`. The answer
must be 0.
