---
id: actions-caches-share-10-gb-per-repository
title: A repository's Actions caches share 10 GB, so only main and a release branch save caches, one entry of each
repos: [all]
domains: [ci]
added: 2026-12-03
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

GitHub keeps 10 GB of Actions caches for each repository. Past that, it evicts the entries that were read least
recently, with no error in any run: a job only finds no cache and starts cold. The shared CI once saved a compiler
cache of up to 2 GB for each build job on every run, pull requests included, under a key that ends in the run id. Every
C++ repository went past 10 GB, and the Nix dependency entries were evicted. The rule in `cpp-ci.yml`: only a push to
main or to a release branch (`vX.Y`) saves a cache, a pull request restores the entries of its base branch, and a job
deletes the older entries of its own prefix on its own branch before it saves. `superbuild.yml` saves on main only.

A release branch needs its own compiler cache when main compiles in another way. After the move of main to C++23, a
C++20 release branch could use 12 of the 292 results that it had used from the cache of main. A run reads the caches of
its own branch and of main, and a pull request also those of its base branch. The documentation of GitHub does not say
if main or the base branch comes first, so the branch is a part of the key.

The budget of a repository with one release branch, at the limits:

| Cache | Main | Release branch |
| --- | --- | --- |
| Compiler caches of all build jobs | 4.0 GB | 3.6 GB |
| Nix compiler caches, 300 MB for each of two systems | 0.6 GB | 0.6 GB |
| Nix dependencies of two systems | 0.8 GB | none |
| Archives | less than 0.05 GB | less than 0.05 GB |

The sum is 9.7 GB. A second pair of Nix dependencies does not fit, so only main saves them, and the job deletes the old
pair before it saves the new one. A second active release branch does not fit at its limits. GitHub deletes an entry
that no run read for 7 days, so the caches of a branch that ended go away.

The largest build of a job, from the first runs of main with these limits (2026-12-25), and what each job can save:

| Repository | One build | Limit on main |
| --- | --- | --- |
| Afterglow | 96 MB | 1333 MB |
| Lambent | 379 MB | 1333 MB |
| phosphor-components | 401 MB | 1333 MB |
| phosphor-shell-libs | 411 MB | 1333 MB |
| phosphor-libs | 505 MB | 1333 MB |
| phosphor-engine-libs | 602 MB | 1333 MB |
| PlasmaZones | 779 MB | 1000 MB |
| Phosphor | 1335 MB | 2000 MB |

The build jobs of a repository share its limit, so a new build job can lower the limit of every job. Phosphor has
two build jobs. A third one would leave 1333 MB for each, and its GCC build would not fit. Change the shares in
`cpp-ci.yml` first. The job log gives the size of the build ("That is N MB of the M MB that this job can save"), and
the run page has a warning when a build outgrows the limit.

A new cache follows the same rule. To choose a limit, take the cache size that `ccache --show-stats` gives in the log
of a run that started cold. Or restore the entry of main in a job and add up the files by the time of their last use:
ccache updates that time at each hit, so the newest group is what one build needs. Check a repository with `gh api
repos/phosphorworks/REPO/actions/cache/usage` and `gh cache list -R phosphorworks/REPO`.

Do not name a workflow variable `CCACHE_*`. ccache reads each such variable as a setting: `CCACHE_PREFIX` is a
command that it runs the compiler through, and every compile fails with `ccache: error: <value>: No such file or
directory`.
