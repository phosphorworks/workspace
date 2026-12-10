---
id: a-pin-bump-must-change-every-recipe
title: A branding or shader-packs pin bump must change every Nix recipe too
repos: [PlasmaZones, Lambent, branding, phosphor-shader-packs, phosphor-libs, phosphor-engine-libs]
domains: [build, packaging]
added: 2026-11-24
---
<!-- SPDX-FileCopyrightText: 2026 Phosphor Works Team -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

A repository repeats each pin in its Nix recipe. A bump of branding or phosphor-shader-packs changes
`cmake/<Project>Dependencies.cmake` and PlasmaZones' `nix/package.nix` or Lambent's `packaging/nix/package.nix`.
phosphor-libs and phosphor-engine-libs pin phosphor-shader-packs for their tests, and their `nix/package.nix`, and
those of the trees that build phosphor-libs with its tests (phosphor-shell-libs, phosphor-components), carry that
archive too. PlasmaZones' dep-pins conventions rule names a Nix recipe that misses the new pin. The recipes of the
packaging repository hold no pin, because its workflows write the pins of the tree that they build. A branding bump
that adds files can still need a change of `debian/copyright` there, on a branch with the same name.
