---
id: ccache-can-drop-entries-that-were-just-used
title: ccache can drop an entry that the last build used, so a limit needs room for two builds
repos: [all]
domains: [ci, build]
added: 2026-12-25
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The symptom: a small change compiles most files again, the restored cache is from the run before, and no input changed.
Do not expect ccache to drop only the oldest entries of the whole cache. When the cache is over its limit, an entry
that was just used can go too, and a large one more often than a small one. A precompiled header is a large entry. When
GCC builds it again, each file that uses it misses too.

This probably happened in PlasmaZones when the limit of a build job went from 2 GB to 1.5 GB. The run that lowered it
hit 95% of the files. The next run missed the shared test header and the 350 or so test files that use it, in all three
GCC jobs. Clang does not use that header and stayed fast. The logs and the tests below support this cause. Nobody
looked into the saved cache.

Small tests with ccache 4.14.1, with 4 large and 280 small entries in a build and 40 small ones changed in each run:

| Limit and trim | Runs that lost a large entry | Small entries lost |
| --- | --- | --- |
| 1.05 builds, `ccache --cleanup` | 20 of 24 | 2203 of 5760 |
| 2 builds, `ccache --cleanup` | 0 of 24 | 84 of 5760 |
| 2 builds, `ccache --evict-older-than` with the age of the run | 0 of 24 | 0 of 5760 |

An earlier test at 2 builds lost 6 of 96 large entries, so two builds make the loss rare, not impossible.

`ccache --cleanup` removes nothing from a cache below its limit. On the cache of one real build of phosphor-components
(399 MB) it removed nothing at 94% of the limit. At 105% it removed 77 of 2128 entries, and 2 of them were among the 20
largest. Do not test this on a cache whose files you copied or deleted by hand: the files with the name `stats` hold
the size that ccache believes. Set the times of the entries and let `ccache --evict-older-than` remove them.

The rules:

- Give the limit during a build room for two full builds, and measure one build first (`ccache --show-stats` after a
  cold build). The limit of what you save needs room for one build, if the unused entries went before.
- To shrink a cache, remove what the run did not use (`ccache --evict-older-than <seconds>s`). After a build that
  stopped early, this removes good entries too. Do it then only when the cache is above its limit, where a cleanup
  would drop entries without a choice.
- `ccache --evict-older-than` does not apply the size limit, so run `ccache --cleanup` after it.
- Give the build a high limit, and cut the cache to a smaller one before you save it. `cpp-ci.yml` does this.
- Do not do that where a run can skip a part of the build. The Nix job takes pinned libraries from another cache, so
  their entries look unused.
- Before you blame the limit, count the files that include a changed header. phosphor-engine-libs missed 110 of 446
  files because `EngineRuntime.h` had changed.
