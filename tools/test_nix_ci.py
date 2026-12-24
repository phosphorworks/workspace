#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests tools/nix-ci/ccache-arguments.sh, which changes the compiler's arguments before ccache sees them.

The cases with a compiler need ccache and g++, and skip without them.
"""

import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent / 'nix-ci' / 'ccache-arguments.sh'
LIBS = '/nix/store/' + 'a' * 32 + '-phosphor-libs-' + '1' * 40
OTHER_LIBS = '/nix/store/' + 'b' * 32 + '-phosphor-libs-' + '2' * 40
QT = '/nix/store/' + 'c' * 32 + '-qtbase-6.11.0'


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self.top = self.build('build')

    def build(self, name):
        top = self.root / name
        top.mkdir()
        return top

    def run_script(self, command, *arguments, top=None, **env):
        # -e: the wrapper that sources the script runs with it.
        return subprocess.run(
            ['bash', '-ec', f'script=$1; shift; source "$script"; {command}', 'bash', SCRIPT, *arguments],
            env={'PATH': os.environ['PATH'], 'NIX_BUILD_TOP': str(self.top if top is None else top), **env},
            check=True, capture_output=True, text=True).stdout

    def rewrite(self, *arguments, **options):
        return self.run_script('printf "%s\\0" "$@"', *arguments, **options).split('\0')[:-1]


class PinnedLibraries(Case):
    def test_include_directories_of_a_pinned_library(self):
        link = f'{self.top}/.ccache-arguments/store-phosphor-libs'
        self.assertEqual(
            self.rewrite('-isystem', f'{LIBS}/include', f'-I{LIBS}/include/Sub', '-isystem' + LIBS),
            ['-isystem', f'{link}/include', f'-I{link}/include/Sub', '-isystem' + link])
        self.assertEqual(os.readlink(link), LIBS)

    def test_a_library_that_the_build_compiles(self):
        library = f'{self.top}/source/build/_deps/phosphor-engine-libs-' + '3' * 40
        link = f'{self.top}/.ccache-arguments/source-phosphor-engine-libs'
        self.assertEqual(
            self.rewrite(f'-DDIR="{library}"', f'-I{library}/libs/a/include', '-o', 'a.o', '-c',
                         f'{library}/libs/a/a.cpp')[:-2],
            [f'-DDIR="{library}"', f'-I{link}/libs/a/include', '-o', 'a.o', '-c', f'{link}/libs/a/a.cpp'])
        self.assertEqual(os.readlink(link), library)

    def test_other_arguments_stay(self):
        arguments = ['a b.o', '', '-isystem', f'{QT}/include', f'-DDATA="{LIBS}/share"', f'{LIBS}/lib/libA.so',
                     f'-L{LIBS}/lib', f'-Wl,-rpath,{LIBS}/lib', '-o', 'a']
        self.assertEqual(self.rewrite(*arguments), arguments)

    def test_a_second_store_path_of_a_library_stays(self):
        link = f'{self.top}/.ccache-arguments/store-phosphor-libs'
        self.assertEqual(self.rewrite(f'-I{LIBS}/include', f'-I{OTHER_LIBS}/include'),
                         [f'-I{link}/include', f'-I{OTHER_LIBS}/include'])

    def test_outside_a_build(self):
        self.assertEqual(self.rewrite('-c', f'-I{LIBS}/include', top=''), ['-c', f'-I{LIBS}/include'])


class HeaderHash(Case):
    def hash(self, name, files, **env):
        top = self.build(name)
        for path, text in files.items():
            (top / path).parent.mkdir(parents=True, exist_ok=True)
            (top / path).write_text(text)
        *arguments, option, directory = self.rewrite('-c', 'a.cpp', top=top, **env)
        self.assertEqual((arguments, option), (['-c', 'a.cpp'], '-idirafter'))
        self.assertTrue(pathlib.Path(directory).is_dir())
        return pathlib.Path(directory).relative_to(top)

    def test_what_changes_it(self):
        files = {'s/CMakeLists.txt': 'project(a)', 's/a.cpp': '1', 's/a.h': '1', 's/build/CMakeFiles/x1/a': ''}
        env = {'out': '/nix/store/1-a', 'cmakeFlags': '-DP=/nix/store/1-a/lib', 'buildInputs': LIBS}
        first = self.hash('first', files, **env)
        same = {'s/CMakeLists.txt': 'project(a)', 's/a.cpp': '2', 's/a.h': '2', 's/build/CMakeFiles/x2/a': ''}
        self.assertEqual(first, self.hash('content', same, **{
            **env, 'out': '/nix/store/2-a', 'cmakeFlags': '-DP=/nix/store/2-a/lib'}))
        self.assertNotEqual(first, self.hash('new-header', {**files, 's/b.h': ''}, **env))
        self.assertNotEqual(first, self.hash('cmake', {**files, 's/CMakeLists.txt': 'project(b)'}, **env))
        self.assertNotEqual(first, self.hash('flags', files, **{**env, 'cmakeFlags': '-DB=ON'}))
        self.assertNotEqual(first, self.hash('pin', files, **{**env, 'buildInputs': OTHER_LIBS}))
        self.assertNotEqual(first, self.hash('propagated', files, **{**env, 'propagatedBuildInputs': LIBS}))

    def test_it_stays_during_the_build(self):
        first = self.rewrite('-c', 'a.cpp')
        (self.top / 'generated.h').touch()
        self.assertEqual(self.rewrite('-c', 'a.cpp'), first)

    def test_a_precompiled_header_has_no_direct_mode(self):
        arguments = ['-include', '/b/cmake_pch.hxx', '-c', 'a.cpp']
        self.assertEqual(self.run_script('echo "$CCACHE_NODIRECT $*"', *arguments).split(), ['true', *arguments])


@unittest.skipUnless(shutil.which('ccache') and shutil.which('g++'), 'needs ccache and g++')
class Compile(Case):
    def compile(self, name, files, precompile=False, source='a.cpp'):
        """Compile a.cpp of a new build in the shared cache. Return the object and the ccache result.

        With precompile, cmake_pch.hxx is precompiled first and a.cpp uses it, as CMake does.
        """
        top = self.build(name)
        for path, text in files.items():
            (top / path).parent.mkdir(parents=True, exist_ok=True)
            (top / path).write_text(text)
        log = self.root / f'{name}.log'

        def run(*arguments):
            # The options of default.nix that matter here.
            subprocess.run(['bash', '-ec', 'script=$1; shift; source "$script"; ccache g++ "$@"', 'bash', SCRIPT,
                            '-I', 'first', '-isystem', 'second', *arguments],
                           env={'PATH': os.environ['PATH'], 'NIX_BUILD_TOP': str(top), 'NIX_CI_CXX': 'g++',
                                'CCACHE_DIR': str(self.root / 'cache'), 'CCACHE_BASEDIR': str(top),
                                'CCACHE_NOHASHDIR': 'true', 'CCACHE_STATSLOG': str(log),
                                'CCACHE_SLOPPINESS': 'pch_defines,time_macros,include_file_mtime,include_file_ctime'},
                           check=True, capture_output=True, text=True, cwd=top)

        if precompile:
            (top / 'cmake_pch.hxx.cxx').touch()
            run('-x', 'c++-header', '-include', f'{top}/cmake_pch.hxx', '-o', 'cmake_pch.hxx.gch', '-c',
                f'{top}/cmake_pch.hxx.cxx')
            run('-include', f'{top}/cmake_pch.hxx', '-o', 'a.o', '-c', 'a.cpp')
        else:
            run('-c', f'{top}/{source}', '-o', 'a.o')
        return (top / 'a.o').read_bytes(), log.read_text()

    def test_macro_of_a_precompiled_header(self):
        files = {'cmake_pch.hxx': '#include "v.h"\n', 'first/v.h': '#define V "old"\n',
                 'a.cpp': 'const char *text = V;\n'}
        self.assertIn(b'old', self.compile('cold', files, precompile=True)[0])
        self.assertNotIn('\ncache_miss', self.compile('same', files, precompile=True)[1])
        changed, _ = self.compile('changed', {**files, 'first/v.h': '#define V "new"\n'}, precompile=True)
        self.assertIn(b'new', changed)

    def test_hits_and_new_headers(self):
        files = {'CMakeLists.txt': '', 'second/v.h': 'const char *text = "old";\n',
                 'a.cpp': '#include <v.h>\n#if __has_include(<opt.h>)\nconst char *more = "opt";\n#endif\n'}
        self.assertIn('cache_miss', self.compile('cold', files)[1])
        self.assertIn('direct_cache_hit', self.compile('same', files)[1])
        # Another CMake file: not the direct mode, but the same source.
        self.assertIn('preprocessed_cache_hit', self.compile('cmake', {**files, 'CMakeLists.txt': 'project(b)'})[1])
        changed, log = self.compile('changed', {**files, 'second/v.h': 'const char *text = "changed";\n'})
        self.assertIn('cache_miss', log)
        self.assertIn(b'changed', changed)
        # A pinned library that the build compiles, at another commit.
        pinned = {'CMakeLists.txt': '', 'deps/phosphor-a-libs-%s/a.h': 'inline int a = 1;\n',
                  'deps/phosphor-a-libs-%s/a.cpp': '#include "a.h"\nint *b = &a;\n'}
        for name, commit, result in ('pin1', '1' * 40, 'cache_miss'), ('pin2', '2' * 40, 'preprocessed_cache_hit'):
            log = self.compile(name, {path.replace('%s', commit): text for path, text in pinned.items()},
                               source=f'deps/phosphor-a-libs-{commit}/a.cpp')[1]
            self.assertIn(f'\n{result}', log)
        shadowed, _ = self.compile('shadowed', {**files, 'first/v.h': 'const char *text = "first";\n'})
        self.assertIn(b'first', shadowed)
        optional, _ = self.compile('optional', {**files, 'first/opt.h': ''})
        self.assertIn(b'opt\0', optional)


if __name__ == '__main__':
    unittest.main()
