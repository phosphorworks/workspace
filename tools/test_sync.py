# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests of tools/sync --pins, the pin check that the pins job of cpp-ci.yml runs on every pull request. The
libraries are git repositories under a temporary directory, which --forge serves as file:// URLs (no network).

  python3 -I tools/test_sync.py
"""

import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

SYNC = Path(__file__).resolve().parent / 'sync'
loader = importlib.machinery.SourceFileLoader('sync', str(SYNC))
sync = importlib.util.module_from_spec(importlib.util.spec_from_loader('sync', loader))
loader.exec_module(sync)

# No configuration or repository of the user reaches the test repositories (commit signing, GIT_DIR from a hook).
GIT_ENV = {**{k: v for k, v in os.environ.items() if not k.startswith('GIT_') and k != 'GITHUB_ACTIONS'},
           'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}


def git_in(where, *args):
    return subprocess.run(['git', '-C', str(where), *args], check=True, capture_output=True, text=True,
                          env=GIT_ENV).stdout.strip()


def pin_file(prefix, pins, test_deps=()):
    text = ''.join(f'set({prefix}_DEP_{name}_VERSION "{commit}")\n' for name, commit in pins.items())
    if test_deps:
        text += f'set({prefix}_TEST_DEPS {" ".join(test_deps)})\n'
    return text


def library(forge, name, files):
    """A repository NAME under FORGE with FILES in one commit, served as a forge serves it, and its commit."""
    where = forge / name
    where.mkdir(parents=True)
    git_in(where, 'init', '--quiet')
    # A GitHub remote gives any commit by its hash, and partial clones.
    git_in(where, 'config', 'uploadpack.allowAnySHA1InWant', 'true')
    git_in(where, 'config', 'uploadpack.allowFilter', 'true')
    return commit(where, files)


def commit(where, files):
    """Commit FILES in the repository WHERE, and its commit."""
    for rel, text in files.items():
        (where / rel).parent.mkdir(parents=True, exist_ok=True)
        (where / rel).write_text(text)
    git_in(where, 'add', '.')
    git_in(where, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'x')
    return git_in(where, 'rev-parse', 'HEAD')


class Pins(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.forge = self.tmp / 'forge'
        # Two commits of a library that pins nothing.
        self.OLD = library(self.forge, 'phosphor-libs', {'README.md': 'old\n'})
        self.NEW = commit(self.forge / 'phosphor-libs', {'README.md': 'new\n'})
        self.components = library(self.forge, 'phosphor-components', {
            'cmake/PhosphorComponentsDependencies.cmake': pin_file('C', {'phosphor-libs': self.OLD})})
        self.consumer = self.tmp / 'consumer'
        (self.consumer / 'cmake').mkdir(parents=True)

    def run_pins(self, pins, actions=False, test_deps=()):
        (self.consumer / 'cmake/AppDependencies.cmake').write_text(pin_file('A', pins, test_deps))
        env = {**GIT_ENV, **({'GITHUB_ACTIONS': 'true'} if actions else {})}
        return subprocess.run([sys.executable, '-I', str(SYNC), '--pins', 'cmake/AppDependencies.cmake',
                               '--forge', self.forge.as_uri()], cwd=self.consumer, capture_output=True, text=True,
                              env=env)

    def test_the_same_pins_pass(self):
        result = self.run_pins({'phosphor-libs': self.OLD, 'phosphor-components': self.components})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('agree with the pins of phosphor-components', result.stdout)

    def test_a_pin_that_differs_names_both_pins(self):
        result = self.run_pins({'phosphor-libs': self.NEW, 'phosphor-components': self.components})
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'cmake/AppDependencies.cmake: pins phosphor-libs at {self.NEW[:8]}, but the '
                      f'phosphor-components it pins ({self.components[:8]}) pins phosphor-libs at {self.OLD[:8]}',
                      result.stdout)
        self.assertIn('1 problem(s)', result.stdout)
        self.assertNotIn('::error', result.stdout)

    def test_under_github_actions_a_problem_is_an_annotation(self):
        result = self.run_pins({'phosphor-libs': self.NEW, 'phosphor-components': self.components}, actions=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('::error file=cmake/AppDependencies.cmake::cmake/AppDependencies.cmake pins phosphor-libs',
                      result.stdout)

    def test_a_commit_that_the_forge_does_not_have(self):
        result = self.run_pins({'phosphor-components': '3' * 40})
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'pins phosphor-components at 33333333, but its pin file cannot be read from '
                      f'{self.forge.as_uri()}/phosphor-components (fatal: ', result.stdout)

    def test_a_pin_for_the_library_s_own_tests_is_not_compared(self):
        lib = library(self.forge, 'phosphor-engine-libs', {
            'cmake/PhosphorEngineLibsDependencies.cmake': pin_file('E', {'phosphor-libs': self.OLD},
                                                                   test_deps=['phosphor-libs'])})
        result = self.run_pins({'phosphor-libs': self.NEW, 'phosphor-engine-libs': lib})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('agree with the pins of phosphor-engine-libs, phosphor-libs', result.stdout)

    def test_a_library_with_no_pin_file_passes(self):
        result = self.run_pins({'phosphor-libs': self.NEW})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('agree with the pins of phosphor-libs', result.stdout)

    def test_a_pin_of_another_project_is_not_fetched(self):
        # The forge has no such repository: a fetch would fail.
        result = self.run_pins({'luau': self.NEW, 'phosphor-components': self.components, 'phosphor-libs': self.OLD})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_pin_file_whose_blob_cannot_be_fetched_is_a_problem(self):
        # The fetch of the commit and its trees works, then the forge goes away before the lazy fetch of the blob.
        read = sync.remote_pin_reader(self.forge.as_uri(), self.tmp / 'clones')
        original = sync.pin_file_at

        def forge_gone(git_dir, *args, **kwargs):
            if Path(git_dir).name == 'phosphor-components':
                shutil.rmtree(self.forge / 'phosphor-components', ignore_errors=True)
            return original(git_dir, *args, **kwargs)

        text = pin_file('A', {'phosphor-libs': self.OLD, 'phosphor-components': self.components})
        # No GIT_DIR of a hook and no configuration of the user reach the git commands of the reader.
        with unittest.mock.patch.dict(os.environ, GIT_ENV, clear=True), \
                unittest.mock.patch.object(sync, 'pin_file_at', forge_gone), \
                unittest.mock.patch.object(sync, 'REMOTE_TRIES', 1):
            problems = sync.pin_problems(None, None, text=text, reader=read)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(f'pins phosphor-components at {self.components[:8]}, but its pin file cannot be read',
                      problems[0])
        self.assertIn('(the fetch of the blob of the pin file failed)', problems[0])

    def read_after(self, *faults):
        """Read phosphor-components while its first fetches fail with FAULTS (the text of git, or None for no answer).
        The pin file or the error, and the count of fetches."""
        read = sync.remote_pin_reader(self.forge.as_uri(), self.tmp / 'clones')
        original, left, fetches = subprocess.run, list(faults), []

        def run(command, *args, **kwargs):
            if 'fetch' in command:
                fetches.append(command)
                if left:
                    fault = left.pop(0)
                    if fault is None:
                        # The killed git leaves the lock of the shallow fetch.
                        (Path(command[command.index('-C') + 1]) / 'shallow.lock').touch()
                        raise subprocess.TimeoutExpired(command, sync.REMOTE_TIMEOUT)
                    return subprocess.CompletedProcess(command, 128, '', fault)
            return original(command, *args, **kwargs)

        with unittest.mock.patch.dict(os.environ, GIT_ENV, clear=True), \
                unittest.mock.patch.object(subprocess, 'run', run), \
                unittest.mock.patch.object(sync, 'REMOTE_PAUSE', 0):
            try:
                return read('phosphor-components', self.components), len(fetches)
            except sync.PinUnreadable as error:
                return str(error), len(fetches)

    def test_a_network_fault_is_tried_again(self):
        url = "fatal: unable to access 'https://forge/phosphor-components/': "
        for fault in (None, url + 'Could not resolve host: forge', url + 'The requested URL returned error: 503',
                      url + 'The requested URL returned error: 429', url + 'The requested URL returned error: 403',
                      'error: RPC failed; curl 56 reset'):
            with self.subTest(fault=fault):
                text, fetches = self.read_after(fault)
                self.assertIn(self.OLD, text)
                self.assertEqual(fetches, 2)

    def test_a_network_fault_that_stays_is_a_problem(self):
        text, fetches = self.read_after(None, None, None)
        self.assertIn(f'(no answer in {sync.REMOTE_TIMEOUT} s)', text)
        self.assertEqual(fetches, 3)

    def test_a_real_error_is_not_tried_again(self):
        for error in ("fatal: unable to access 'https://forge/x/': The requested URL returned error: 404",
                      'fatal: remote error: upload-pack: not our ref ' + '3' * 40):
            with self.subTest(error=error):
                text, fetches = self.read_after(error)
                self.assertIn(error, text)
                self.assertEqual(fetches, 1)

    def test_a_missing_pin_file_fails(self):
        result = subprocess.run([sys.executable, '-I', str(SYNC), '--pins', 'cmake/None.cmake', '--forge',
                                 self.forge.as_uri()], cwd=self.consumer, capture_output=True, text=True, env=GIT_ENV)
        self.assertEqual(result.returncode, 1)
        self.assertIn('no such pin file', result.stdout)


class WorktreeRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.main_ws = self.tmp / 'workspace'
        self.main_ws.mkdir()
        git_in(self.main_ws, 'init', '--quiet', '-b', 'main')
        commit(self.main_ws, {'README.md': 'ws\n'})

    def test_main_checkout_returns_itself(self):
        self.assertEqual(sync.main_workspace_dir(self.main_ws), self.main_ws)

    def test_git_worktree_under_dot_worktrees_resolves_to_main(self):
        wt = self.tmp / '.worktrees' / 'feat-x' / 'workspace'
        wt.parent.mkdir(parents=True)
        git_in(self.main_ws, 'worktree', 'add', '--quiet', '-b', 'feat-x', str(wt))
        self.assertEqual(sync.main_workspace_dir(wt), self.main_ws)
        self.assertEqual(sync.main_workspace_dir(wt).parent, self.tmp)

    def test_claude_worktree_resolves_to_main(self):
        wt = self.main_ws / '.claude' / 'worktrees' / 'agent-1'
        wt.parent.mkdir(parents=True)
        git_in(self.main_ws, 'worktree', 'add', '--quiet', '-b', 'agent-1', str(wt))
        self.assertEqual(sync.main_workspace_dir(wt), self.main_ws)

    def test_synthetic_dot_worktrees_path_resolves_to_main(self):
        wt = self.tmp / '.worktrees' / 'synthetic' / 'workspace'
        wt.mkdir(parents=True)
        self.assertEqual(sync.main_workspace_dir(wt), self.main_ws)

    def test_git_worktree_ignores_inherited_git_dir_env(self):
        wt = self.tmp / '.worktrees' / 'env-test' / 'workspace'
        wt.parent.mkdir(parents=True)
        git_in(self.main_ws, 'worktree', 'add', '--quiet', '-b', 'env-test', str(wt))
        poisoned = {**GIT_ENV, 'GIT_DIR': str(self.tmp / 'bogus.git'), 'GIT_WORK_TREE': str(self.tmp / 'bogus'),
                    'GIT_COMMON_DIR': str(self.tmp / 'bogus.git')}
        with unittest.mock.patch.dict(os.environ, poisoned, clear=True):
            self.assertEqual(sync.main_workspace_dir(wt), self.main_ws)

    def test_repo_dir_prefers_same_change_set_worktree_then_main_sibling(self):
        wt_ws = self.tmp / '.worktrees' / 'feat-x' / 'workspace'
        wt_lib = self.tmp / '.worktrees' / 'feat-x' / 'phosphor-libs'
        main_app = self.tmp / 'PlasmaZones'
        wt_ws.mkdir(parents=True)
        (wt_lib / '.git').mkdir(parents=True)
        (main_app / '.git').mkdir(parents=True)
        with unittest.mock.patch.object(sync, 'HERE', wt_ws), \
                unittest.mock.patch.object(sync, 'ROOT', self.tmp):
            self.assertEqual(sync.repo_dir('workspace'), wt_ws)
            self.assertEqual(sync.repo_dir('phosphor-libs'), wt_lib)
            self.assertEqual(sync.repo_dir('PlasmaZones'), main_app)


if __name__ == '__main__':
    unittest.main()
