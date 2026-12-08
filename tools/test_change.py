# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests of tools/change push: the title and text that each new pull request of a change set gets, and the
"Change set" section that links them, with a fake gh and git (no network).

  python3 -I tools/test_change.py
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import os
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader('change', os.path.join(HERE, 'change'))
spec = importlib.util.spec_from_loader('change', loader)
ch = importlib.util.module_from_spec(spec)
loader.exec_module(ch)

REPOS = ['phosphor-libs', 'PlasmaZones', 'workspace']


class FakeGitHub:
    """The branches and pull requests of a change set. It records each gh and git command."""

    def __init__(self, branches, prs=None):
        self.branches = branches  # repo -> commits ahead of origin/main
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
                mock.patch.object(ch, 'run', self.run), \
                mock.patch.object(ch, 'git', self.git), \
                contextlib.redirect_stdout(out):
            ch.cmd_push(args)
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

    def test_every_pull_request_lists_the_set(self):
        gh = FakeGitHub({'phosphor-libs': 1, 'PlasmaZones': 1, 'workspace': 1})
        gh.push()
        self.assertEqual(set(gh.edited), set(REPOS))
        for repo in REPOS:
            body = gh.prs[repo]['body']
            self.assertTrue(body.startswith(f'body of {repo}'))
            for other in REPOS:
                self.assertIn(f'phosphorworks/{other}#{gh.prs[other]["number"]}', body)


if __name__ == '__main__':
    unittest.main()
