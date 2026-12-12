<!--
SPDX-FileCopyrightText: 2026 Phosphor Works Team
SPDX-License-Identifier: GPL-3.0-or-later
-->

# Validation gates for a generated theme

Run every gate. A gate you skipped is a claim you cannot make. Report each one's real output.

## 0. Where the packs live while you work

Run every command from the PlasmaZones worktree. The packs belong to phosphor-shader-packs, and
the gates locate them by directory shape. The checker `phosphor-pack-validate` detects a pack's
family from the sibling `shared/` directory and resolves includes from it. The schema script
reads the pack metadata and curves from the tree that `PHOSPHOR_SHADER_PACKS_DIR` names, which
must hold `packs/<family>/shared/` for each family and `curves/`. So the scratchpad mirrors the
phosphor-shader-packs layout, with each family's shared pieces linked from the pinned tree:

```bash
T=$PWD/scratchpad/<theme>
mkdir -p $T/packs/{surface,animation,overlay,pointer} $T/curves \
         $T/renders $T/sets/{motionsets,decorationsets,overlaysets}
PINNED=$(python3 tools/pinned_shader_packs.py)
for f in surface animation overlay pointer; do ln -sfn $PINNED/packs/$f/shared $T/packs/$f/shared; done
export PHOSPHOR_SHADER_PACKS_DIR=$T
```

Packs go in `$T/packs/<family>/<id>/`, curves in `$T/curves/`, set files in `$T/sets/<kind>/`.
For `--into repo`, the packs go into a phosphor-shader-packs worktree instead. Then
`PHOSPHOR_SHADER_PACKS_DIR` names that worktree. Every gate below is written against `$P`:

```bash
P=$T/packs                                  # scratchpad, or --into user
P=<phosphor-shader-packs worktree>/packs    # --into repo
```

`$T` and `$P` are absolute paths. The schemas live in `data/schemas/` of the pinned
phosphor-libs tree, which the script finds from the PlasmaZones pin file.

## 1. Schema (fast, author-time)

```bash
python3 tools/validate-json-schemas.py $P/animation/<id>/metadata.json $P/overlay/<id>/metadata.json \
    $P/surface/<id>/metadata.json $P/../curves/<theme>-settle.json $P/../curves/<theme>-release.json
```

The script matches each absolute path against the globs of its `SCHEMA_MAP`, which name the tree
in `PHOSPHOR_SHADER_PACKS_DIR`. The last line of output reads `OK (N file(s) validated)`. N MUST
equal the number of files you passed. A file that no glob matches is named in a failure line,
with exit 1. With no file arguments, the script validates every mapped file, the whole tree in
`PHOSPHOR_SHADER_PACKS_DIR` included.

Then check the prose of the metadata and curves:

```bash
python3 tools/check-conventions.py --rules pack-data-prose,shared-param-text
```

## 2. Shader compile: `phosphor-pack-validate`

Binary: `build/bin/phosphor-pack-validate`, built by the default target from the pinned
phosphor-engine-libs tree. Needs `glslang` or `glslangValidator` on PATH for animation, surface
and pointer packs, and HARD-FAILS without it.

```bash
build/bin/phosphor-pack-validate --animation $P/animation/<id>
build/bin/phosphor-pack-validate --overlay   $P/overlay/<id>
build/bin/phosphor-pack-validate --surface   $P/surface/<id>
# or auto-detect on several packs at once (the sibling shared/ link is what makes detection work):
build/bin/phosphor-pack-validate $P/animation/<a> $P/overlay/<b> $P/surface/<c>
```
Exit 0 = all OK, 1 = errors, 2 = usage. It checks metadata parse, appliesTo tokens, param
types/ids and slot budget, texture paths, buffer shaders, the strip and main() entry
contracts, and compiles frag (+vert, + buffer passes) with the same scaffold and preamble
the runtime uses. It does NOT check prose, license, categories, blurRadius slot order, or
visual output.

For every animation class, this CLI compiles the fragment and declared vertex for both
KWin and the Qt-RHI settings preview, plus the default preview vertex when applicable.
Both branches must pass. The bundled bake tests below provide additional runtime coverage;
compilation alone does not establish correct rendering or motion.

`--emit-preamble` writes a `p_generated.glsl` sidecar for editor autocomplete. It is
gitignored; delete it before handing over anyway.

## 3. The bundled-tree tests (only for `--into repo`)

These tests read the pinned packs. To run them against the phosphor-shader-packs worktree, configure
once with `-DBUILD_TESTING=ON -DCPM_phosphor-shader-packs_SOURCE=<worktree>`, build with `-j8`, then:

```bash
ctest --test-dir build -N | grep -E 'strip_pack_contract|shell_chrome'   # both are conditional targets, see below
ctest --test-dir build --output-on-failure -R 'shader_validate|animation_shader|strip_pack|pack_validators|animation_pack_bakes|pack_model_detection|zone_entry_scaffold|zone_uniform|shell_chrome|decoration'
```
Gates that iterate every bundled pack:
- `test_animation_shader_param_wiring`: category must be in the canonical list;
  description/author/version/category non-empty; hand-written `#define ... customParams[n]`
  must match slot order (use `p_` accessors and this never bites).
- `test_animation_shader_bake` (the VERTEX stage of every pack under the strict SPIR-V
  target), `test_animation_shader_preamble_bake` (each daemon-eligible `effect.frag`
  through the full runtime assembly), `test_animation_shader_kwin_bake` (kwin dialect,
  every pack, needs GL 4.5 and QSKIPs without it), `test_animation_entry_scaffold`.
- `test_zone_entry_scaffold`: every bundled OVERLAY pack through the zone scaffold. No other
  compile-level sweep of that tree exists apart from `shader_validate_bundled`
  (`test_pack_model_detection` walks it for family detection only). `test_zone_uniform_extension`
  pins the shared overlay header's UBO layout that all of them depend on.
- `test_strip_pack_contract`: a `strip` pack must be identity at zero motion, must not paint
  the gap, must stay inside the edge band. Built only with `PLASMAZONES_USE_KDE_FRAMEWORKS=ON` and
  `PLASMAZONES_BUILD_KWIN_EFFECT=ON`.
- `shader_validate_bundled`, `shader_validate_animations`, `shader_validate_surface`,
  `shader_validate_pointer`.

The `decoration` term matches the decoration settings-controller tests, which iterate no
packs; they are cheap and worth running, but they are not pack sweeps. If the `-N` listing
above lacks the two conditional targets, the strip and surface-tree checks did not run and
the suite reads clean without them: reconfigure with those flags before claiming the gate.

Run the full suite before handing over: `ctest --test-dir build --output-on-failure`
(use `dbus-run-session` if daemon tests complain about the bus).

## 4. Prose and license (`check-conventions.py` covers packs inside the repo; check a scratchpad pack by hand)

```bash
grep -nE '"(name|description)".*(—|&mdash;| - |;)' $P/animations/<id>/metadata.json $P/overlays/<id>/metadata.json $S/<id>/metadata.json
grep -nE '"#[0-9a-fA-F]{8}"' $P/animations/<id>/metadata.json $P/overlays/<id>/metadata.json $S/<id>/metadata.json
grep -L 'SPDX-License-Identifier' $P/animations/<id>/* $P/overlays/<id>/* $S/<id>/*
head -2 $P/animations/<id>/effect.frag $S/<id>/effect.frag $P/overlays/<id>/effect.frag
```
Expected: no em-dash (typed or as the `&mdash;` escape), no clause-splicing semicolon and no
spaced hyphen in any `name`/`description`; every eight-digit color is alpha-FIRST
(`#AARRGGBB`), since every family parses colors with `QColor` and a CSS-style `#RRGGBBAA` is
misread silently rather than rejected; every `.frag`/`.vert`/`.glsl` has the header. License
per CLAUDE.md "License": a new PlasmaZones-original animation or surface pack says
`LGPL-2.1-or-later` and an overlay says `GPL-3.0-or-later`, while a port of GPL upstream code
stays `GPL-3.0-or-later` with a second `SPDX-FileCopyrightText` line for the upstream author.
The bundled surface tree is mixed (seven packs are GPL: the glass/blur family plus duotone
and mosaic), so a surface sibling saying GPL is not a defect. `metadata.json` and curves carry NO header.

Also check: no rule-of-three flourish, no "not just X, but Y", no "Label: payload" colon,
present tense, reverse leg described.

## 5. Set and profile files

- Filename equals `slugify(name).json`.
- No `baseline` key in set files. Motion sets use `version: 2`; decoration and overlay
  sets use `version: 1`. Non-empty `overrides`.
- Every `path` exists in the domain taxonomy (`../phosphor-libs/libs/phosphor-animation/src/profilepaths.cpp`,
  the decoration surface tables that `profiles.md` lists).
  Overlay paths instead follow `../phosphor-engine-libs/libs/phosphor-placement-settings/src/pages/overlayspagecontroller_sets.cpp`:
  `overlay:global` or a layout override. Check registry UUIDs as described in `profiles.md`.
- Every pack id in a chain or `effectId` exists in the generated set or the bundled tree.
- Every parameter override names a declared param of that pack with a value inside min/max.
- Every curve name referenced by a profile exists as a file or a built-in typeId. The
  resolver in `tools/check-animation-profiles.py` (`curve_reference_resolves(spec,
  shipped_curves)`) encodes the exact rule; its own `plasmazones/data/profiles` target no longer exists,
  so import the function and call it on your set and profile files, passing the NEW theme
  curves' file stems as `shipped_curves`, or every `<theme>-settle` reference reports
  unresolved.
- Motion set: run the mechanical both-halves check from `profiles.md`
  ("Motion set: rules that bite") and paste its output. A set that quietly carries no packs
  applies cleanly, changes the durations, and leaves every animation on the pack it already
  had, with no error anywhere to notice.

## 6. Live smoke test (when the user's session is available)

Install into the user dirs (never `cmake --install`, never sudo). `$P` is the scratchpad
copy for `--into user`, the phosphor-shader-packs worktree after `--into repo`:
```bash
cp -r $P/animation/<id> ~/.local/share/phosphor-works/shaders/animations/
cp -r $P/overlay/<id>   ~/.local/share/phosphor-works/shaders/overlays/
cp -r $P/surface/<id>   ~/.local/share/phosphor-works/shaders/surface/
cp $P/../curves/<theme>-*.json ~/.local/share/phosphor-works/curves/
cp $T/sets/motionsets/<slug>.json     ~/.local/share/phosphor-works/motionsets/
cp $T/sets/decorationsets/<slug>.json ~/.local/share/phosphor-works/decorationsets/
cp $T/sets/overlaysets/<slug>.json    ~/.local/share/phosphor-works/overlaysets/
```
Registries hot-reload on file change (50 ms debounce). A brand-new directory in a watched
root is picked up; if a pack does not appear, that is the case to check first.

Re-run the validator against the INSTALLED copy, not only the source tree:
```bash
build/bin/phosphor-pack-validate ~/.local/share/phosphor-works/shaders/animations/<id> ~/.local/share/phosphor-works/shaders/overlays/<id> ~/.local/share/phosphor-works/shaders/surface/<id>
```
An installed pack has no sibling `shared/`, so the validator resolves the family's helpers
through the XDG data chain, normally `/usr/share/phosphor-works/shaders/<family>/shared`. That is a
different lookup from the sibling one a scratchpad or source-tree pack uses, and a pack that
validates there can still fail once installed. It presupposes an installed PlasmaZones. On a
machine without one the auto-detect run warns `no sibling shared/ marker, validating as an
overlay pack` for EVERY family, since no marker was found anywhere: it means the installed
helpers were not found, a non-overlay pack is then checked against the wrong family, and an
overlay pack is by luck checked as the right one and fails its includes. So on the installed
re-run pass the family flags
(`--animation`, `--overlay`, `--surface`) so a failure is the real include miss, and if the
helpers are absent copy `$PINNED/packs/<family>/shared` beside the pack in the user dir for the check
only (in the installed layout the sibling is searched first, then the XDG chain), then remove
it.
Then verify in `journalctl --user -f | grep -i plasmazones` that the pack loads with no
"Skipping ... schema validation" and no shader compile warnings, and open Settings →
Appearance → Animations → Library, Settings → Appearance → Decorations → Library and
Settings → Appearance → Overlays → Library to see the live previews. A flat gray preview means the compile failed and Qt
swallowed the log; re-run the validator.

Check each pack at its declared defaults for parameter wiring, rendering, alpha, scaling,
event endpoints and reverse-leg behavior. If the session is unavailable, report which
runtime checks could not be performed.

## 7. Technical review pass

Dispatch `phosphor-works:shader-reviewer` on the new pack directories and `phosphor-works:build-reviewer`
on the metadata, curves and set files. Scope their review to shader contracts, integration,
runtime correctness and project rules. Fix technical findings and re-run gates 1 to 5.
These reviewers establish technical correctness. The separate visual development loop in
`visual-development.md` establishes whether rendered output meets the user's brief.
Neither review uses existing shader implementations as an aesthetic standard.
