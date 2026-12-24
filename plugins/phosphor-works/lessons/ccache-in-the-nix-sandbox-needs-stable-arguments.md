---
id: ccache-in-the-nix-sandbox-needs-stable-arguments
title: ccache in the Nix sandbox misses on every file until the arguments stop changing with the output hash
repos: [all]
domains: [ci, packaging]
added: 2026-12-24
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

The Nix job of the shared CI compiles through ccache (`tools/nix-ci`). `ccacheStdenv` with a cache directory in
`extra-sandbox-paths` builds, but it does not hit on its own. Three arguments change although no input changed:

- nixpkgs passes `-frandom-seed` with the hash of the output. `CCACHE_SLOPPINESS=random_seed` leaves it out of the
  hash.
- The store path of a pinned library is in each `-isystem`, and it changes with every pin.
  `tools/nix-ci/ccache-arguments.sh` gives ccache a link with a fixed name.
- The source directory of a pinned archive has the commit in its name. `CCACHE_BASEDIR` makes the paths relative when
  the library is a derivation of its own. The same script gives a fixed name to a library that the app compiles in
  `_phosphor_deps/NAME-COMMIT`.

The direct mode of ccache can return an old object: it does not see a new header that comes first in the include path,
or that `__has_include` finds. `ccache-arguments.sh` adds an empty include directory whose name is a hash of the file
names and the CMake files, so such a change goes through the preprocessor.

Every file in the store has the same mtime, so the default `CCACHE_COMPILERCHECK=mtime` takes two compilers for one.
Use the store path of the compiler wrapper. The Nix build users cannot enter `/home/runner`, so a sandbox path below
it fails with `getting attributes of path: Permission denied`. The step "Compiler cache statistics" shows the hits.
