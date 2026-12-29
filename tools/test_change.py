# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests of tools/change push: the title and text that each new pull request of a change set gets, the
"Change set" section that links them, and the refusal of pins that differ, with a fake gh and git (no network).

  python3 -I tools/test_change.py
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader('change', os.path.join(HERE, 'change'))
spec = importlib.util.spec_from_loader('change', loader)
ch = importlib.util.module_from_spec(spec)
loader.exec_module(ch)

REPOS = ['phosphor-libs', 'PlasmaZones', 'workspace']


class FakeGitHub:
    """The branches and pull requests of a change set. It records each gh and git command."""

    def __init__(self, branches, prs=None, mismatches=None):
        self.branches = branches  # repo -> commits ahead of origin/main
        self.mismatches = dict(mismatches or {})  # repo -> the pins that differ from a library's
        self.prs = dict(prs or {})  # repo -> pull request JSON
        self.created = {}  # repo -> the gh pr create command
        self.pushed = []
        self.edited = {}

    def members(self, name):
        return [(repo, True, repo in self.prs) for repo in REPOS if repo in self.branches]

    def run(self, cmd, cwd=None, check=True):
        repo = cmd[cmd.index('--repo') + 1].split('/')[1]
        if cmd[:3] == ['gh', 'pr', 'create']:
            self.created[repo] = cmd
            title = cmd[cmd.index('--title') + 1] if '--title' in cmd else f'subject of {repo}'
            self.prs[repo] = {'number': len(self.prs) + 1, 'state': 'OPEN', 'title': title,
                              'body': f'body of {repo}'}
            return mock.Mock(stdout=f'https://github.com/phosphorworks/{repo}/pull/{self.prs[repo]["number"]}\n')
        if cmd[:3] == ['gh', 'pr', 'edit']:
            self.prs[repo]['body'] = cmd[cmd.index('--body') + 1]
            self.edited[repo] = self.prs[repo]['body']
            return mock.Mock(stdout='')
        raise AssertionError(f'unexpected command {cmd}')

    def git(self, repo, *args, check=True):
        if args[0] == 'push':
            self.pushed.append(repo)
            return mock.Mock(stdout='')
        raise AssertionError(f'unexpected git {args}')

    def push(self, *argv):
        args = mock.Mock(name='args')
        args.name = 'feat/x'
        args.title, args.body_file = [], []
        it = iter(argv)
        for flag in it:
            {'--title': args.title, '--body-file': args.body_file}[flag].append(next(it))
        out = io.StringIO()
        with mock.patch.object(ch, 'members', self.members), \
                mock.patch.object(ch, 'repos', lambda: REPOS), \
                mock.patch.object(ch, 'ahead', lambda repo, name, local: self.branches[repo]), \
                mock.patch.object(ch, 'unpushed', lambda repo, name, local, remote: 0 if remote else 1), \
                mock.patch.object(ch, 'pull_request', lambda repo, name: self.prs.get(repo)), \
                mock.patch.object(ch, 'slug', lambda repo: f'phosphorworks/{repo}'), \
                mock.patch.object(ch, 'checkout', lambda repo, name: f'/w/{repo}'), \
                mock.patch.object(ch, 'checked_out', lambda repo, name: f'/w/{repo}'), \
                mock.patch.object(ch, 'pin_mismatches', lambda repo, where, rev: self.mismatches.get(repo, [])), \
                mock.patch.object(ch, 'run', self.run), \
                mock.patch.object(ch, 'git', self.git), \
                contextlib.redirect_stdout(out):
            self.status = ch.cmd_push(args)
        return out.getvalue()


class Push(unittest.TestCase):
    def test_each_new_pull_request_takes_its_own_commit_messages(self):
        gh = FakeGitHub({'phosphor-libs': 1, 'PlasmaZones': 1})
        gh.push()
        for repo in ('phosphor-libs', 'PlasmaZones'):
            self.assertIn('--fill', gh.created[repo])
            self.assertNotIn('--title', gh.created[repo])
        self.assertEqual(gh.prs['phosphor-libs']['title'], 'subject of phosphor-libs')
        self.assertEqual(gh.prs['PlasmaZones']['title'], 'subject of PlasmaZones')

    def test_a_plain_title_for_several_new_pull_requests_is_refused_before_a_push(self):
        gh = FakeGitHub({'phosphor-libs': 1, 'PlasmaZones': 1})
        with self.assertRaises(SystemExit) as caught:
            gh.push('--title', 'feat: one title', '--body-file', '/tmp/body.md')
        self.assertIn('REPO=', str(caught.exception))
        self.assertEqual(gh.pushed, [])
        self.assertEqual(gh.created, {})

    def test_a_title_for_each_repository(self):
        gh = FakeGitHub({'phosphor-libs': 2, 'PlasmaZones': 1})
        gh.push('--title', 'phosphor-libs=feat(x): add the api', '--body-file', 'phosphor-libs=/tmp/libs.md',
                '--title', 'PlasmaZones=feat: use the api')
        libs, pz = gh.created['phosphor-libs'], gh.created['PlasmaZones']
        self.assertEqual(libs[libs.index('--title') + 1], 'feat(x): add the api')
        self.assertEqual(libs[libs.index('--body-file') + 1], '/tmp/libs.md')
        self.assertEqual(pz[pz.index('--title') + 1], 'feat: use the api')
        self.assertIn('--fill', pz)
        self.assertNotIn('--body-file', pz)

    def test_a_title_with_an_equals_sign_is_not_a_repository(self):
        gh = FakeGitHub({'workspace': 1})
        gh.push('--title', 'fix: a=b in the guard')
        cmd = gh.created['workspace']
        self.assertEqual(cmd[cmd.index('--title') + 1], 'fix: a=b in the guard')

    def test_a_plain_title_goes_to_the_only_new_pull_request(self):
        opened = {'number': 7, 'state': 'OPEN', 'title': 'libs', 'body': 'libs text'}
        gh = FakeGitHub({'phosphor-libs': 1, 'PlasmaZones': 1}, prs={'phosphor-libs': opened})
        gh.push('--title', 'feat: use the api')
        self.assertEqual(list(gh.created), ['PlasmaZones'])
        cmd = gh.created['PlasmaZones']
        self.assertEqual(cmd[cmd.index('--title') + 1], 'feat: use the api')
        self.assertEqual(gh.prs['phosphor-libs']['title'], 'libs')

    def test_a_body_file_needs_a_title_for_its_repository(self):
        gh = FakeGitHub({'phosphor-libs': 1, 'PlasmaZones': 1})
        with self.assertRaises(SystemExit):
            gh.push('--title', 'PlasmaZones=feat: x', '--body-file', 'phosphor-libs=/tmp/libs.md')
        self.assertEqual(gh.created, {})

    def test_a_repository_outside_the_set_is_refused(self):
        gh = FakeGitHub({'phosphor-libs': 1})
        with self.assertRaises(SystemExit):
            gh.push('--title', 'PlasmaZones=feat: x')

    def test_a_repository_with_pins_that_differ_is_not_pushed(self):
        gh = FakeGitHub({'phosphor-libs': 1, 'PlasmaZones': 1}, mismatches={
            'PlasmaZones': ['pins phosphor-libs at 370f246e, but the phosphor-components it pins (3f535ed2) pins '
                            'phosphor-libs at 6484e8fc']})
        out = gh.push('--title', 'PlasmaZones=feat: use the api')
        self.assertEqual(gh.pushed, ['phosphor-libs'])
        self.assertEqual(list(gh.created), ['phosphor-libs'])
        self.assertIn('PlasmaZones: pins phosphor-libs at 370f246e', out)
        self.assertIn('tools/change pin DEP COMMIT feat/x', out)
        self.assertEqual(gh.status, 1)

    def test_every_pull_request_lists_the_set(self):
        gh = FakeGitHub({'phosphor-libs': 1, 'PlasmaZones': 1, 'workspace': 1})
        gh.push()
        self.assertEqual(set(gh.edited), set(REPOS))
        for repo in REPOS:
            body = gh.prs[repo]['body']
            self.assertTrue(body.startswith(f'body of {repo}'))
            for other in REPOS:
                self.assertIn(f'phosphorworks/{other}#{gh.prs[other]["number"]}', body)


# No configuration or repository of the user reaches the test repositories (commit signing, GIT_DIR from a hook).
GIT_ENV = {**{k: v for k, v in os.environ.items() if not k.startswith('GIT_')},
           'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}


def git_in(where, *args):
    subprocess.run(['git', '-C', str(where), *args], check=True, capture_output=True, env=GIT_ENV)


def pin_file(prefix, pins):
    return ''.join(f'set({prefix}_DEP_{name}_VERSION "{commit}")\n' for name, commit in pins.items())


def commit_repo(where, files):
    """A git repository at WHERE with FILES committed, and its commit."""
    where.mkdir(parents=True)
    git_in(where, 'init', '--quiet')
    for rel, text in files.items():
        (where / rel).parent.mkdir(parents=True, exist_ok=True)
        (where / rel).write_text(text)
    git_in(where, 'add', '.')
    git_in(where, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'x')
    return subprocess.run(['git', '-C', str(where), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                          check=True, env=GIT_ENV).stdout.strip()


class Pins(unittest.TestCase):
    """The pin check of tools/sync that push uses, on real git repositories, from a change set's worktree."""

    OLD, NEW = '1' * 40, '2' * 40

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        # The library is a main checkout only. The set has a worktree of workspace and of the consumer.
        self.lib = commit_repo(self.tmp / 'phosphor-components', {
            'cmake/PhosphorComponentsDependencies.cmake': pin_file('C', {'phosphor-libs': self.OLD})})
        self.set_root = self.tmp / '.worktrees' / 'feat-x'
        self.sync = ch.sync()
        patcher = mock.patch.object(self.sync, 'ROOT', self.set_root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def consumer(self, libs):
        where = self.set_root / 'phosphor-engine-libs'
        commit_repo(where, {'cmake/PhosphorEngineLibsDependencies.cmake': pin_file(
            'E', {'phosphor-libs': libs, 'phosphor-components': self.lib})})
        return where

    def test_a_library_outside_the_set_is_read_from_its_main_checkout(self):
        self.assertEqual(self.sync.history_dir('phosphor-components'), self.tmp / 'phosphor-components')

    def test_a_pin_that_differs_from_the_library_s(self):
        where = self.consumer(self.NEW)
        problems = ch.pin_mismatches('phosphor-engine-libs', where)
        self.assertEqual(problems, [f'pins phosphor-libs at {self.NEW[:8]}, but the phosphor-components it pins '
                                    f'({self.lib[:8]}) pins phosphor-libs at {self.OLD[:8]}'])

    def test_a_commit_that_no_checkout_has(self):
        where = self.set_root / 'phosphor-engine-libs'
        commit_repo(where, {'cmake/PhosphorEngineLibsDependencies.cmake': pin_file(
            'E', {'phosphor-components': '3' * 40})})
        self.assertEqual(ch.pin_mismatches('phosphor-engine-libs', where),
                         ['pins phosphor-components at 33333333, which origin does not have either. A pin names a '
                          'commit on origin'])

    def test_the_same_pins_pass(self):
        self.assertEqual(ch.pin_mismatches('phosphor-engine-libs', self.consumer(self.OLD)), [])

    def test_the_committed_pins_are_checked_not_the_working_tree(self):
        where = self.consumer(self.NEW)
        (where / 'cmake/PhosphorEngineLibsDependencies.cmake').write_text(pin_file(
            'E', {'phosphor-libs': self.OLD, 'phosphor-components': self.lib}))
        self.assertEqual(len(ch.pin_mismatches('phosphor-engine-libs', where)), 1)


class WorktreeRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.main_ws = self.tmp / 'workspace'
        commit_repo(self.main_ws, {'README.md': 'ws\n'})

    def test_main_checkout_resolves_to_itself(self):
        self.assertEqual(ch.main_workspace_dir(self.main_ws), self.main_ws)

    def test_git_worktree_resolves_to_main_workspace_and_sibling_root(self):
        wt = self.tmp / '.worktrees' / 'set-a' / 'workspace'
        wt.parent.mkdir(parents=True)
        git_in(self.main_ws, 'worktree', 'add', '--quiet', '-b', 'set-a', str(wt))
        self.assertEqual(ch.main_workspace_dir(wt), self.main_ws)
        self.assertEqual(ch.main_workspace_dir(wt).parent, self.tmp)

    def test_synthetic_worktree_resolves_to_main_workspace(self):
        wt = self.tmp / '.worktrees' / 'set-b' / 'workspace'
        wt.mkdir(parents=True)
        self.assertEqual(ch.main_workspace_dir(wt), self.main_ws)

    def test_git_worktree_ignores_inherited_git_dir_env(self):
        wt = self.tmp / '.worktrees' / 'set-c' / 'workspace'
        wt.parent.mkdir(parents=True)
        git_in(self.main_ws, 'worktree', 'add', '--quiet', '-b', 'set-c', str(wt))
        poisoned = {**GIT_ENV, 'GIT_DIR': str(self.tmp / 'bogus.git'), 'GIT_WORK_TREE': str(self.tmp / 'bogus'),
                    'GIT_COMMON_DIR': str(self.tmp / 'bogus.git')}
        with mock.patch.dict(os.environ, poisoned, clear=True):
            self.assertEqual(ch.main_workspace_dir(wt), self.main_ws)


class ListAndClean(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.origin = self.tmp / 'origin'
        self.origin.mkdir()
        self.main_ws = self.tmp / 'workspace'
        self.main_ws.mkdir()

    def make_repo(self, name):
        """A bare origin and a cloned main checkout for NAME."""
        bare = self.origin / f'{name}.git'
        bare.mkdir(parents=True)
        git_in(bare, 'init', '--quiet', '--bare', '-b', 'main')
        checkout = self.tmp / name
        git_in(self.tmp, 'clone', '--quiet', str(bare), str(checkout))
        (checkout / 'README.md').write_text(f'{name}\n')
        git_in(checkout, 'add', 'README.md')
        git_in(checkout, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'init')
        git_in(checkout, 'push', '--quiet', '-u', 'origin', 'main')
        return bare, checkout

    def test_list_reports_active_sets_and_empty_dirs(self):
        wt_root = self.tmp / '.worktrees'
        (wt_root / 'empty-set').mkdir(parents=True)
        (wt_root / 'active-set' / 'PlasmaZones' / '.git').mkdir(parents=True)
        (wt_root / 'active-set' / 'phosphor-libs' / '.git').mkdir(parents=True)
        (wt_root / 'stray-set' / 'notes').mkdir(parents=True)
        out = io.StringIO()
        with mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'repos', lambda: ['phosphor-libs', 'PlasmaZones', 'workspace']), \
                contextlib.redirect_stdout(out):
            rc = ch.cmd_list(mock.Mock())
        self.assertEqual(rc, 0)
        lines = out.getvalue().strip().splitlines()
        self.assertEqual(lines, [
            'active-set\tphosphor-libs, PlasmaZones',
            'empty-set\t(empty)',
            'stray-set\t(no worktrees)',
        ])

    def test_clean_fetches_origin_main_before_ahead_check(self):
        bare, checkout = self.make_repo('Phosphor')
        wt = self.tmp / '.worktrees' / 'feat-a' / 'Phosphor'
        wt.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '-b', 'feat/a', str(wt))
        (wt / 'file.txt').write_text('hello\n')
        git_in(wt, 'add', 'file.txt')
        git_in(wt, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'feat')
        # Simulate the PR merging on origin/main while local refs/remotes/origin/main is still stale.
        git_in(wt, 'push', '--quiet', str(bare), 'feat/a:main')
        git_in(checkout, 'update-ref', 'refs/remotes/origin/main', 'refs/heads/main')
        # Before fetch, local origin/main is stale so ahead > 0.
        stale_ahead = int(subprocess.run(
            ['git', '-C', str(checkout), 'rev-list', '--count', 'origin/main..feat/a'],
            capture_output=True, text=True, check=True, env=GIT_ENV).stdout.strip())
        self.assertEqual(stale_ahead, 1)

        out = io.StringIO()
        with mock.patch.dict(os.environ, GIT_ENV, clear=True), \
                mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.main_ws), \
                mock.patch.object(ch, 'repos', lambda: ['Phosphor']), \
                mock.patch.object(ch, 'pull_request', lambda repo, name: None), \
                contextlib.redirect_stdout(out):
            args = mock.Mock(name='args', all=False)
            args.name = 'feat/a'
            rc = ch.cmd_clean(args)
        self.assertEqual(rc, 0)
        self.assertFalse(wt.exists())
        self.assertFalse(wt.parent.exists())
        self.assertIn('deleted the local branch feat/a', out.getvalue())

    def head_oid(self, where):
        return subprocess.run(
            ['git', '-C', str(where), 'rev-parse', 'HEAD'],
            capture_output=True, text=True, check=True, env=GIT_ENV).stdout.strip()

    def test_clean_all_prunes_empty_dirs_and_cleans_merged_sets_only(self):
        _, checkout = self.make_repo('Phosphor')
        # 1. Empty dir under .worktrees
        empty_dir = self.tmp / '.worktrees' / 'stale-empty'
        empty_dir.mkdir(parents=True)
        # 2. Merged PR set (headRefOid matches)
        wt_merged = self.tmp / '.worktrees' / 'feat-done' / 'Phosphor'
        wt_merged.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '-b', 'feat/done', str(wt_merged))
        (wt_merged / 'done.txt').write_text('done\n')
        git_in(wt_merged, 'add', 'done.txt')
        git_in(wt_merged, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'done')
        done_oid = self.head_oid(wt_merged)
        # 3. Closed PR set with matching headRefOid (must be cleaned)
        wt_closed = self.tmp / '.worktrees' / 'feat-closed' / 'Phosphor'
        wt_closed.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '-b', 'feat/closed', str(wt_closed))
        (wt_closed / 'closed.txt').write_text('closed\n')
        git_in(wt_closed, 'add', 'closed.txt')
        git_in(wt_closed, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'closed')
        closed_oid = self.head_oid(wt_closed)
        # 4. Closed PR set with extra local commits (must be kept)
        wt_closed_extra = self.tmp / '.worktrees' / 'feat-closed-extra' / 'Phosphor'
        wt_closed_extra.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '-b', 'feat/closed-extra', str(wt_closed_extra))
        (wt_closed_extra / 'extra.txt').write_text('extra\n')
        git_in(wt_closed_extra, 'add', 'extra.txt')
        git_in(wt_closed_extra, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'extra')
        # 5. Open PR set (must be kept)
        wt_open = self.tmp / '.worktrees' / 'feat-open' / 'Phosphor'
        wt_open.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '-b', 'feat/open', str(wt_open))
        (wt_open / 'wip.txt').write_text('wip\n')
        git_in(wt_open, 'add', 'wip.txt')
        git_in(wt_open, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'wip')
        # 6. Fresh 0-commit PR-less worktree from another session (must be kept without --include-empty)
        wt_fresh = self.tmp / '.worktrees' / 'feat-fresh' / 'Phosphor'
        wt_fresh.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '-b', 'feat/fresh', str(wt_fresh))

        prs = {
            'feat/done': {'number': 1, 'state': 'MERGED', 'headRefOid': done_oid},
            'feat/closed': {'number': 2, 'state': 'CLOSED', 'headRefOid': closed_oid},
            'feat/closed-extra': {'number': 3, 'state': 'CLOSED', 'headRefOid': '0' * 40},
            'feat/open': {'number': 4, 'state': 'OPEN', 'headRefOid': self.head_oid(wt_open)},
        }

        out = io.StringIO()
        with mock.patch.dict(os.environ, GIT_ENV, clear=True), \
                mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.main_ws), \
                mock.patch.object(ch, 'repos', lambda: ['Phosphor']), \
                mock.patch.object(ch, 'pull_request', lambda repo, name: prs.get(name)), \
                contextlib.redirect_stdout(out):
            args = mock.Mock(all=True, include_empty=False)
            args.name = None
            rc = ch.cmd_clean(args)
        self.assertEqual(rc, 0)
        self.assertFalse(empty_dir.exists())
        self.assertFalse(wt_merged.exists())
        self.assertFalse(wt_merged.parent.exists())
        self.assertFalse(wt_closed.exists())
        self.assertFalse(wt_closed.parent.exists())
        self.assertTrue(wt_closed_extra.exists())
        self.assertTrue(wt_open.exists())
        self.assertTrue(wt_fresh.exists())
        self.assertIn('pruned empty directory', out.getvalue())
        self.assertIn('Phosphor: feat/open is not merged or closed, kept', out.getvalue())
        self.assertIn('Phosphor: feat/fresh has no pull request, kept', out.getvalue())

    def test_clean_all_include_empty_prunes_zero_commit_prless_worktrees(self):
        _, checkout = self.make_repo('Phosphor')
        wt_fresh = self.tmp / '.worktrees' / 'feat-fresh' / 'Phosphor'
        wt_fresh.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '-b', 'feat/fresh', str(wt_fresh))
        wt_wip = self.tmp / '.worktrees' / 'feat-wip' / 'Phosphor'
        wt_wip.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '-b', 'feat/wip', str(wt_wip))
        (wt_wip / 'wip.txt').write_text('wip\n')
        git_in(wt_wip, 'add', 'wip.txt')
        git_in(wt_wip, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'wip')

        out = io.StringIO()
        with mock.patch.dict(os.environ, GIT_ENV, clear=True), \
                mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.main_ws), \
                mock.patch.object(ch, 'repos', lambda: ['Phosphor']), \
                mock.patch.object(ch, 'pull_request', lambda repo, name: None), \
                contextlib.redirect_stdout(out):
            args = mock.Mock(all=True, include_empty=True)
            args.name = None
            rc = ch.cmd_clean(args)
        self.assertEqual(rc, 0)
        self.assertFalse(wt_fresh.exists())
        self.assertFalse(wt_fresh.parent.exists())
        self.assertTrue(wt_wip.exists())
        self.assertIn('deleted the local branch feat/fresh', out.getvalue())
        self.assertIn('Phosphor: feat/wip is not merged or closed, kept', out.getvalue())

    def test_clean_refuses_main_and_skips_worktrees_main(self):
        _, checkout = self.make_repo('Phosphor')
        # Direct clean main must be refused without touching main.
        out = io.StringIO()
        with mock.patch.dict(os.environ, GIT_ENV, clear=True), \
                mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.main_ws), \
                mock.patch.object(ch, 'repos', lambda: ['Phosphor']), \
                contextlib.redirect_stdout(out):
            ch.clean_one('main')
        self.assertIn('Refusing to clean branch main', out.getvalue())
        self.assertEqual(
            subprocess.run(['git', '-C', str(checkout), 'rev-parse', '--verify', 'refs/heads/main'],
                           capture_output=True, env=GIT_ENV).returncode, 0)
        # A .worktrees/main folder containing a non-git dir or a worktree on main must never clean main.
        wt_main = self.tmp / '.worktrees' / 'main' / 'Phosphor'
        wt_main.mkdir(parents=True)
        git_in(wt_main, 'init', '--quiet', '-b', 'main')
        (wt_main / 'README.md').write_text('main\n')
        git_in(wt_main, 'add', 'README.md')
        git_in(wt_main, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'm')
        self.assertEqual(ch.worktree_branches(wt_main.parent), [])
        out = io.StringIO()
        with mock.patch.dict(os.environ, GIT_ENV, clear=True), \
                mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.main_ws), \
                mock.patch.object(ch, 'repos', lambda: ['Phosphor']), \
                mock.patch.object(ch, 'pull_request', lambda repo, name: {'number': 9, 'state': 'MERGED', 'headRefOid': self.head_oid(checkout)}), \
                contextlib.redirect_stdout(out):
            args = mock.Mock(all=True, include_empty=True)
            args.name = None
            rc = ch.cmd_clean(args)
        self.assertEqual(rc, 0)
        self.assertTrue(wt_main.exists())
        self.assertEqual(
            subprocess.run(['git', '-C', str(checkout), 'rev-parse', '--verify', 'refs/heads/main'],
                           capture_output=True, env=GIT_ENV).returncode, 0)

    def test_clean_all_skips_stray_non_git_dirs_and_detached_head(self):
        _, checkout = self.make_repo('Phosphor')
        # Create unrelated branches matching folder names to prove no [folder.name] fallback fires.
        git_in(checkout, 'branch', 'stray-set')
        git_in(checkout, 'branch', 'detached-set')
        stray_dir = self.tmp / '.worktrees' / 'stray-set' / 'notes'
        stray_dir.mkdir(parents=True)
        wt_detached = self.tmp / '.worktrees' / 'detached-set' / 'Phosphor'
        wt_detached.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '--detach', str(wt_detached), 'HEAD')
        self.assertEqual(ch.worktree_branches(stray_dir.parent), [])
        self.assertEqual(ch.worktree_branches(wt_detached.parent), [])

        oid = self.head_oid(checkout)
        out = io.StringIO()
        with mock.patch.dict(os.environ, GIT_ENV, clear=True), \
                mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.main_ws), \
                mock.patch.object(ch, 'repos', lambda: ['Phosphor']), \
                mock.patch.object(ch, 'pull_request', lambda repo, name: {'number': 10, 'state': 'MERGED', 'headRefOid': oid}), \
                contextlib.redirect_stdout(out):
            args = mock.Mock(all=True, include_empty=True)
            args.name = None
            rc = ch.cmd_clean(args)
        self.assertEqual(rc, 0)
        self.assertTrue(stray_dir.exists())
        self.assertTrue(wt_detached.exists())
        for br in ('stray-set', 'detached-set'):
            self.assertEqual(
                subprocess.run(['git', '-C', str(checkout), 'rev-parse', '--verify', f'refs/heads/{br}'],
                               capture_output=True, env=GIT_ENV).returncode, 0)

    def test_clean_all_keeps_dirty_merged_worktree(self):
        _, checkout = self.make_repo('Phosphor')
        wt_dirty = self.tmp / '.worktrees' / 'feat-dirty' / 'Phosphor'
        wt_dirty.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '-b', 'feat/dirty', str(wt_dirty))
        (wt_dirty / 'a.txt').write_text('a\n')
        git_in(wt_dirty, 'add', 'a.txt')
        git_in(wt_dirty, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'a')
        dirty_oid = self.head_oid(wt_dirty)
        (wt_dirty / 'untracked.txt').write_text('wip\n')

        out = io.StringIO()
        with mock.patch.dict(os.environ, GIT_ENV, clear=True), \
                mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.main_ws), \
                mock.patch.object(ch, 'repos', lambda: ['Phosphor']), \
                mock.patch.object(ch, 'pull_request', lambda repo, name: {'number': 11, 'state': 'MERGED', 'headRefOid': dirty_oid}), \
                contextlib.redirect_stdout(out):
            args = mock.Mock(all=True, include_empty=False)
            args.name = None
            rc = ch.cmd_clean(args)
        self.assertEqual(rc, 0)
        self.assertTrue(wt_dirty.exists())
        self.assertIn('has uncommitted changes, kept', out.getvalue())

    def test_clean_all_skips_worktree_containing_cwd_and_falls_back_to_main_workspace(self):
        _, checkout = self.make_repo('Phosphor')
        wt_cwd = self.tmp / '.worktrees' / 'feat-cwd' / 'Phosphor'
        wt_cwd.parent.mkdir(parents=True)
        git_in(checkout, 'worktree', 'add', '--quiet', '-b', 'feat/cwd', str(wt_cwd))
        (wt_cwd / 'sub').mkdir()
        (wt_cwd / 'a.txt').write_text('a\n')
        git_in(wt_cwd, 'add', 'a.txt')
        git_in(wt_cwd, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--quiet', '--no-verify', '-m', 'a')
        cwd_oid = self.head_oid(wt_cwd)

        out = io.StringIO()
        with mock.patch.dict(os.environ, GIT_ENV, clear=True), \
                mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.main_ws), \
                mock.patch.object(ch, 'repos', lambda: ['Phosphor']), \
                mock.patch.object(ch, 'pull_request', lambda repo, name: {'number': 12, 'state': 'MERGED', 'headRefOid': cwd_oid}), \
                mock.patch.object(Path, 'cwd', return_value=wt_cwd / 'sub'), \
                contextlib.redirect_stdout(out):
            args = mock.Mock(all=True, include_empty=False)
            args.name = None
            rc = ch.cmd_clean(args)
        self.assertEqual(rc, 0)
        self.assertTrue(wt_cwd.exists())
        self.assertIn('contains the current directory, kept', out.getvalue())

        # If HERE was removed mid-run, repos() and forge() fall back to MAIN_WORKSPACE.
        (self.main_ws / 'sync').mkdir(parents=True, exist_ok=True)
        (self.main_ws / 'sync' / 'repos.json').write_text('{"forge": "https://example.test/org"}\n')
        (self.main_ws / 'workspace.repos').write_text('repositories:\n  Phosphor:\n    type: git\n')
        gone_here = self.tmp / '.worktrees' / 'deleted-set' / 'workspace'
        with mock.patch.object(ch, 'HERE', gone_here), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.main_ws):
            self.assertEqual(ch.forge(), 'https://example.test/org')
            self.assertEqual(ch.repos(), ['Phosphor', 'workspace'])


class ConsumersAndForge(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.ws = self.tmp / 'workspace'
        (self.ws / 'sync').mkdir(parents=True)
        (self.ws / 'sync' / 'repos.json').write_text('{"forge": "https://codeberg.org/myorg"}\n')
        self.COMMIT = 'a' * 40
        commit_repo(self.tmp / 'phosphor-libs', {'README.md': 'libs\n'})
        commit_repo(self.tmp / 'phosphor-components', {
            'cmake/PhosphorComponentsDependencies.cmake': pin_file('C', {'phosphor-libs': self.COMMIT})})
        commit_repo(self.tmp / 'PlasmaZones', {
            'cmake/PlasmaZonesDependencies.cmake': pin_file('PZ', {'phosphor-libs': self.COMMIT})})
        commit_repo(self.tmp / 'branding', {'README.md': 'brand\n'})

    def test_consumers_lists_manifest_repos_that_pin_dep(self):
        out = io.StringIO()
        with mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.ws), \
                mock.patch.object(ch, 'repos', lambda: ['phosphor-libs', 'phosphor-components', 'PlasmaZones', 'branding']), \
                contextlib.redirect_stdout(out):
            rc = ch.cmd_consumers(mock.Mock(dep='phosphor-libs'))
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip().splitlines(), [
            f'phosphor-components\t{self.COMMIT[:8]}',
            f'PlasmaZones\t{self.COMMIT[:8]}',
        ])

    def test_pin_reminds_about_other_consumers_outside_change_set(self):
        new_commit = 'b' * 40
        out = io.StringIO()

        def fake_git(repo, *args, check=True):
            if args[:2] == ('rev-parse', '--verify'):
                return mock.Mock(stdout=new_commit + '\n', returncode=0)
            return mock.Mock(stdout='', returncode=0)

        with mock.patch.object(ch, 'ROOT', self.tmp), \
                mock.patch.object(ch, 'MAIN_WORKSPACE', self.ws), \
                mock.patch.object(ch, 'repos', lambda: ['phosphor-libs', 'phosphor-components', 'PlasmaZones']), \
                mock.patch.object(ch, 'members', lambda name: [('phosphor-libs', True, False), ('phosphor-components', True, False)]), \
                mock.patch.object(ch, 'checked_out', lambda repo, name: None), \
                mock.patch.object(ch, 'git', fake_git), \
                contextlib.redirect_stdout(out):
            args = mock.Mock(dep='phosphor-libs', commit='HEAD')
            args.name = 'feat/pin'
            rc = ch.cmd_pin(args)
        self.assertEqual(rc, 0)
        self.assertIn('Note: other repositories also pin phosphor-libs: PlasmaZones', out.getvalue())

    def test_forge_and_slug_use_repos_json_forge(self):
        with mock.patch.object(ch, 'HERE', self.ws):
            self.assertEqual(ch.forge(), 'https://codeberg.org/myorg')
            self.assertEqual(ch.forge_host(), 'codeberg.org')
            with mock.patch.object(ch, 'git', lambda repo, *args, **kw: mock.Mock(stdout='git@codeberg.org:myorg/PlasmaZones.git\n')):
                self.assertEqual(ch.slug('PlasmaZones'), 'myorg/PlasmaZones')
                self.assertEqual(
                    ch.archive_url('PlasmaZones', self.COMMIT),
                    f'https://codeberg.org/myorg/PlasmaZones/archive/{self.COMMIT}.tar.gz',
                )
            with mock.patch.object(ch, 'git', lambda repo, *args, **kw: mock.Mock(stdout='https://github.com/other/PlasmaZones.git\n')):
                with self.assertRaises(SystemExit) as caught:
                    ch.slug('PlasmaZones')
                self.assertIn('codeberg.org', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
