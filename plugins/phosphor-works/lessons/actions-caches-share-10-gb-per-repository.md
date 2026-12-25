---
id: actions-caches-share-10-gb-per-repository
title: A repository's Actions caches share 10 GB, so only main saves a cache and keeps one entry of each
repos: [all]
domains: [ci]
added: 2026-12-03
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

GitHub keeps 10 GB of Actions caches for each repository. Past that, it evicts the entries that were read least
recently, with no error in any run: a job only finds no cache and starts cold. The shared CI once saved a compiler cache
of up to 2 GB for each build job on every run, pull requests included, under a key that ends in the run id. Every C++
repository went past 10 GB, and the Nix dependency entries were evicted. The rule in `cpp-ci.yml` and `superbuild.yml`:
only a run of main saves a cache, a pull request restores main's entries, and a job deletes the older entries of its own
prefix on main before it saves. The Nix job deletes the dependency entries of older pins after it saves the new one,
because each pin move makes a new key of about 400 MB for each system. The compiler cache of the Nix job
(`tools/nix-ci`) has a limit of 300 MB for each system. The build jobs of a repository share 6 GB, with 2 GB at most for
each, so the caches reach about 8.2 GB while a pin moves. A new cache follows the same rule. To choose a limit, restore
the entry of main in a job and add up the files by the time of their last use: ccache updates that time at each hit, so
the newest group is what one build needs. Check a repository with `gh api repos/phosphorworks/REPO/actions/cache/usage`
and `gh cache list -R phosphorworks/REPO`.

Do not name a workflow variable `CCACHE_*`. ccache reads each such variable as a setting: `CCACHE_PREFIX` is a
command that it runs the compiler through, and every compile fails with `ccache: error: <value>: No such file or
directory`.
