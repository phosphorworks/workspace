#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: LGPL-2.1-or-later
"""Fail when a library repository names an app of the suite.

  python3 tools/check-app-names.py             check every file of the repository that git does not ignore
  python3 tools/check-app-names.py --selftest  check the patterns and the allow-list

A library serves every app through parameters and registrations that the app
supplies. It does not name the apps, their programs, their files or their
symbols: not in code, tests, CMake, documents or comments. A name with the
prefix of an app (PZ_FINALIZE_COLOR, pz_rand, pzCoverRects) names the app
too. The check reads each text file that git tracks or does not ignore, and
its path. The one exception is the release history of CHANGELOG.md: the
sections of released versions, from the first "## [x.y.z]" heading on, keep
their words. The "Unreleased" section is checked.

workspace/tools/sync writes this file from workspace/sync/check-app-names.py
into each library repository. Change it there.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

# Case-insensitive: the app names, in every spelling seen (PlasmaZones,
# plasma-zones, plasma_zones, plasmazoned), and the programs named after
# them. "facet", "aglow", "mullion" and "lanthorn" start a word, so "surfaceT"
# and "SurfaceTheme" do not match. "kzones", "stria" and "lumen" are whole
# words, so "checkZoneSelector", "kZoneSelectorKeys", "industrial", "isTrial",
# "striated" and "lumens" do not match.
NAMES = re.compile(
    r'plasma[-_ ]?zone|(?<![a-z])facet|afterglow|(?<![a-z])aglow|lambent|(?<![a-z])kzones(?![a-z])'
    r'|(?<![a-z])mullion|(?<![a-z])lanthorn|(?<![a-z])stria(?![a-z])|(?<![a-z])lumen(?![a-z])',
    re.IGNORECASE,
)

# Case-sensitive: the abbreviation of an app as the prefix of a name, at the
# start of a word or after an underscore (PZ_FINALIZE_COLOR, pz_rand,
# pzFinalizeColor, test_pzState), and CamelCase identifiers prefixed with
# Lumen or Stria (LumenPlayer, StriaCompiler). "pz" inside a word ("topz",
# "Gpz") does not match, and "PZ" alone, "pzip" or "isTrial" do not either.
PREFIXES = re.compile(r'(?<![A-Za-z0-9])(?:PZ_|pz_|pz[A-Z]|Pz[A-Z]|Lumen[A-Z]|lumen[A-Z]|Stria[A-Z]|stria[A-Z])')

SELF = 'tools/check-app-names.py'
RELEASE_HEADING = re.compile(r'^## \[\d')


def line_hits(text):
    """The matches of the patterns in one line of text."""
    return [m.group(0) for m in NAMES.finditer(text)] + [m.group(0) for m in PREFIXES.finditer(text)]


def checked_lines(path, text):
    """(line number, line) of each line of @p text that the check reads."""
    for number, line in enumerate(text.splitlines(), start=1):
        if Path(path).name == 'CHANGELOG.md' and RELEASE_HEADING.match(line):
            return
        yield number, line


def problems_of(path, text):
    """Each problem of one file: its path, then each line that names an app."""
    out = []
    if line_hits(path):
        out.append(f'{path}: the path names an app ({", ".join(line_hits(path))})')
    if text is None:
        return out
    for number, line in checked_lines(path, text):
        hits = line_hits(line)
        if hits:
            out.append(f'{path}:{number}: names an app ({", ".join(hits)}): {line.strip()[:160]}')
    return out


def read_text(path):
    """The text of @p path, or None for a binary file."""
    data = Path(path).read_bytes()
    if b'\0' in data:
        return None
    return data.decode('utf-8', errors='replace')


def tracked_files():
    # The tracked files and the new ones that git does not ignore.
    out = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'], check=True,
                         capture_output=True).stdout
    return [p for p in out.decode().split('\0') if p and p != SELF and Path(p).is_file()]


def selftest():
    cases = [
        ('a.cpp', '// PlasmaZones passes the subdir', 1),
        ('a.cpp', 'QStringLiteral("plasmazones")', 1),
        ('a.cmake', '# ~/.config/plasma-zones', 1),
        ('a.cpp', 'plasma_zones_rendering', 1),
        ('a.md', 'the Facet settings app', 1),
        ('a.md', 'afterglow ctl and aglow-mux', 1),
        ('a.md', 'lambentctl', 1),
        ('a.md', 'KZones scripts', 1),
        ('a.md', 'the Mullion layout editor', 1),
        ('a.cpp', 'mullionctl', 1),
        ('a.md', 'Lanthorn greeter', 1),
        ('a.cpp', 'lanthorn-core', 1),
        ('a.md', 'the Stria compiler', 1),
        ('a.cmake', 'STRIA_INSTALL_BOOTSTRAP', 1),
        ('a.cpp', 'StriaCompiler compiler;', 1),
        ('a.md', 'the Lumen player', 1),
        ('a.cpp', 'lumen-core', 1),
        ('a.cpp', 'LumenPlayer player;', 1),
        ('a.txt', 'commercial, industrial or non-consumer uses', 0),
        ('a.cpp', 'const bool isTrial = !isTrial;', 0),
        ('a.md', 'striated pattern with striation', 0),
        ('a.md', 'display brightness of 500 lumens and luminance', 0),
        ('a.h', 'template<typename SurfaceT>', 0),
        ('a.h', 'SurfaceTheme surfaceFacets', 0),
        ('a.h', 'decorationPopupZoneSelectorPath()', 0),
        ('a.h', 'clampZonesToScreen(zones)', 0),
        ('a.h', 'checkZoneSelectorTrigger()', 0),
        ('a.h', 'checkZoneSelectorTrigger(kZoneSelectorKeys)', 0),
        ('a.md', 'an app passes its own subdir', 0),
        ('a.glsl', '#ifndef PZ_FINALIZE_COLOR', 1),
        ('a.cpp', '"vec4 pzFinalizeColor(vec4 c)"', 1),
        ('a.glsl', 'float pz_rand(vec2 p)', 1),
        ('a.cpp', 'void testValueForField_pzStateFields()', 1),
        ('a.cpp', 'PzCrossing crossing;', 1),
        ('a.glsl', '#define PHOSPHOR_FINALIZE_COLOR(c) phosphorFinalizeColor(c)', 0),
        ('a.cpp', 'float topz = gpzScale; // PZ alone, pzip', 0),
    ]
    failed = 0
    for path, text, want in cases:
        got = len(problems_of(path, text))
        if got != want:
            print(f'selftest: {text!r} gave {got} problem(s), not {want}')
            failed += 1
    changelog = ('# Changelog\n\n## [Unreleased]\n\n- Remove the PlasmaZones path.\n\n'
                 '## [0.1.0] - 2026-11-26\n\n- PlasmaZones pins it.\n')
    got = problems_of('CHANGELOG.md', changelog)
    if len(got) != 1 or not got[0].startswith('CHANGELOG.md:5:'):
        print(f'selftest: the CHANGELOG gave {got}, not one problem on line 5')
        failed += 1
    if len(problems_of('libs/plasmazones-core/a.txt', None)) != 1:
        print('selftest: a path that names an app gave no problem')
        failed += 1
    if failed:
        print(f'selftest: {failed} case(s) failed')
        return 1
    print(f'selftest: {len(cases) + 2} cases passed')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--selftest', action='store_true', help='check the patterns and the allow-list, then stop')
    args = parser.parse_args()
    if args.selftest:
        return selftest()
    problems = []
    for path in tracked_files():
        problems += problems_of(path, read_text(path))
    for p in problems:
        print(p)
    if problems:
        print(f'{len(problems)} place(s) name an app. A library takes what is specific to an app as a parameter or a '
              'registration that the app supplies. Write "an app" in a comment, and a neutral name in test data.')
        return 1
    print('No tracked file names an app.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
