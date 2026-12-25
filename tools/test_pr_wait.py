# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests of tools/pr-wait: its parsing, its classification of a pull request, the check of the head
commit before a merge (with a fake gh), the check for a stale copy (with temporary git repositories),
and the state file of a run with its lock.

  python3 -I tools/test_pr_wait.py
"""

import contextlib
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader('pr_wait', os.path.join(HERE, 'pr-wait'))
spec = importlib.util.spec_from_loader('pr_wait', loader)
pw = importlib.util.module_from_spec(spec)
loader.exec_module(pw)

STATE_HOME = None


def setUpModule():
    # Every run of main() keeps a state file: keep it out of the state directory of the user.
    global STATE_HOME
    STATE_HOME = tempfile.mkdtemp(prefix='pr-wait-test-')
    os.environ['XDG_STATE_HOME'] = STATE_HOME


def tearDownModule():
    shutil.rmtree(STATE_HOME, ignore_errors=True)


def run(name, status='COMPLETED', conclusion=None):
    return {'__typename': 'CheckRun', 'name': name, 'status': status, 'conclusion': conclusion,
            'detailsUrl': f'https://github.com/o/r/actions/runs/1/job/{len(name)}'}


def pr(state='OPEN', draft=False, mergeable='MERGEABLE'):
    return {'state': state, 'isDraft': draft, 'mergeable': mergeable}


class Parse(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(pw.parse('Lambent#26'), ('phosphorworks', 'Lambent', 26))
        self.assertEqual(pw.parse('phosphor-libs:75'), ('phosphorworks', 'phosphor-libs', 75))
        self.assertEqual(pw.parse('someone/thing#3'), ('someone', 'thing', 3))
        self.assertEqual(pw.parse('https://github.com/phosphorworks/workspace/pull/88'),
                         ('phosphorworks', 'workspace', 88))

    def test_bad(self):
        with self.assertRaises(SystemExit):
            pw.parse('not a pr')


class Checks(unittest.TestCase):
    def test_a_running_check_is_pending(self):
        # GitHub reports a running check with no conclusion: that is not a pass.
        found = pw.checks([run('Build', status='IN_PROGRESS', conclusion=None)])
        self.assertEqual(found[0][1], 'PENDING')

    def test_status_contexts(self):
        found = pw.checks([{'__typename': 'StatusContext', 'context': 'ci/x', 'state': 'EXPECTED', 'targetUrl': ''},
                           {'__typename': 'StatusContext', 'context': 'ci/y', 'state': 'SUCCESS', 'targetUrl': ''}])
        self.assertEqual([s for _, s, _ in found], ['PENDING', 'SUCCESS'])


class Classify(unittest.TestCase):
    def c(self, contexts, merge=False, **state):
        return pw.classify(pr(**state), pw.checks(contexts), merge)

    def test_all_passed(self):
        self.assertEqual(self.c([run('A', conclusion='SUCCESS'), run('B', conclusion='SKIPPED')]), 'passed')

    def test_waits_while_one_runs(self):
        self.assertIsNone(self.c([run('A', conclusion='SUCCESS'), run('B', status='IN_PROGRESS')]))

    def test_fails_at_once_while_others_run(self):
        # One failure decides: the other checks are not waited for.
        self.assertEqual(self.c([run('A', conclusion='FAILURE'), run('B', status='QUEUED')]), 'failed')

    def test_cancelled_and_timed_out_fail(self):
        for conclusion in ('CANCELLED', 'TIMED_OUT', 'ACTION_REQUIRED', 'STARTUP_FAILURE'):
            self.assertEqual(self.c([run('A', conclusion=conclusion)]), 'failed', conclusion)

    def test_no_checks_waits(self):
        self.assertIsNone(self.c([]))

    def test_conflict_before_checks(self):
        self.assertEqual(self.c([run('A', status='IN_PROGRESS')], mergeable='CONFLICTING'), 'conflict')

    def test_closed_and_merged(self):
        self.assertEqual(self.c([], state='CLOSED'), 'closed')
        self.assertEqual(self.c([run('A', conclusion='FAILURE')], state='MERGED'), 'merged')

    def test_draft_only_matters_for_merge(self):
        green = [run('A', conclusion='SUCCESS')]
        self.assertEqual(self.c(green, draft=True), 'passed')
        self.assertEqual(self.c(green, merge=True, draft=True), 'draft')

    def test_never_merges_another_persons_pr(self):
        green = [run('A', conclusion='SUCCESS')]
        theirs = dict(pr(), mine=False)
        self.assertEqual(pw.classify(theirs, pw.checks(green), True), 'not-mine')
        self.assertEqual(pw.classify(theirs, pw.checks(green), False), 'passed')


class NoChecks(unittest.TestCase):
    # A repository whose workflows run on pull requests never counts as having no checks: a late Actions
    # queue left Afterglow#189 and #194 with no check for 10 minutes, and pr-wait merged them untested.
    def test_a_repository_with_pull_request_ci_waits(self):
        self.assertFalse(pw.no_checks([], False, 3600, 600, has_pr_ci=True))

    def test_a_repository_without_pull_request_ci_counts_as_none(self):
        self.assertTrue(pw.no_checks([], False, 601, 600, has_pr_ci=False))

    def test_not_before_the_limit_or_after_a_check(self):
        self.assertFalse(pw.no_checks([], False, 599, 600, has_pr_ci=False))
        self.assertFalse(pw.no_checks([], True, 601, 600, has_pr_ci=False))
        self.assertFalse(pw.no_checks([('A', 'PENDING', '')], False, 601, 600, has_pr_ci=False))


class Triggers(unittest.TestCase):
    def test_pull_request_triggers(self):
        for text in ('on:\n  push:\n    branches: [main]\n  pull_request:\n',
                     'on: [push, pull_request]\n',
                     'on: pull_request\n',
                     'on:\n  - push\n  - pull_request\n',
                     'on:\n  pull_request_target:\n    types: [opened]\n'):
            self.assertTrue(pw.runs_on_pull_requests(text), text)

    def test_other_triggers(self):
        for text in ('on:\n  workflow_call:\n    inputs: {}\n',
                     'on:\n  schedule:\n    - cron: "0 3 * * *"\n  workflow_dispatch:\n',
                     'on: push\njobs:\n  a:\n    if: github.event_name == \'pull_request\'\n'):
            self.assertFalse(pw.runs_on_pull_requests(text), text)


HEAD = '2c09cab07468230a5fa7844c2df3e8fa1428dcce'


class FakeGitHub:
    """Answers the gh calls of pr-wait for one PR, o/r#1, whose head is HEAD. graphql holds the GraphQL
    checks, rest_runs the REST check runs. Each check is (name, status, conclusion), in GraphQL case, with
    the id of its workflow run as an optional fourth value. runs holds the workflow runs of HEAD, each
    (id, workflow, event, conclusion). The check suite of a run has the id of the run + 1000."""

    def __init__(self, graphql, rest_runs=None, rest_head=HEAD, checked=HEAD, workflows=('completed',),
                 statuses=(), total=None, stack=False, async_states=({'status': 'merged'},), put=None,
                 put_rc=0, poll_rc=(), below=(), base='main', runs=None, branch='topic', users=(),
                 in_stack=None, own=True, above=(), refs=()):
        # users: the open PRs whose base is branch, as (number, stack), or None when GitHub does not answer.
        # above: what each read of an open PR above gives after the merge, as (state, merged, base) or None when
        # GitHub does not answer. refs: whether the branch is there at each read, or None. The last value stays.
        self.branch, self.users, self.in_stack, self.own = branch, users, in_stack, own
        self.above, self.refs, self.reads = list(above) or [('open', False, base)], list(refs) or [False], 0
        self.runs = runs
        self.base = base
        self.stack, self.async_states, self.polls = stack, async_states, 0
        self.put = put if put is not None else {'status': 'pending', 'details': {'message': 'Merge request enqueued.', 'uuid': 'u1'}}
        self.put_rc, self.poll_rc, self.below = put_rc, list(poll_rc), list(below)
        self.graphql, self.rest_head, self.checked, self.total = graphql, rest_head, checked, total
        self.rest_runs = graphql if rest_runs is None else rest_runs
        self.workflows, self.statuses = workflows, statuses
        self.merges = []

    def __call__(self, *args):
        def ok(*values):
            return subprocess.CompletedProcess(args, 0, '\n'.join(json.dumps(v) for v in values), '')
        if args[:2] == ('api', 'graphql'):
            nodes = [dict(run(n, status=st, conclusion=c), checkSuite={'databaseId': i[0] + 1000 if i else 1})
                     for n, st, c, *i in self.graphql]
            suites = [{'databaseId': i + 1000, 'conclusion': c, 'workflowRun': {
                'databaseId': i, 'event': e, 'url': '', 'workflow': {'databaseId': w, 'name': w}}}
                for i, w, e, c in self.runs or ()]
            # The suite of an app that is not GitHub Actions has no workflow run.
            suites.append({'databaseId': 1, 'conclusion': None, 'workflowRun': None})
            commit = {'oid': self.checked, 'checkSuites': {'nodes': suites}, 'statusCheckRollup': {'contexts': {
                'totalCount': len(nodes) if self.total is None else self.total, 'nodes': nodes}}}
            return ok({'data': {'viewer': {'login': 'me'}, 'repository': {'defaultBranchRef': {'name': 'main'}, 'pullRequest': {
                'state': 'OPEN', 'isDraft': False, 'mergeable': 'MERGEABLE', 'url': '', 'headRefOid': HEAD,
                'baseRefName': self.base,
                'author': {'login': 'me'}, 'commits': {'nodes': [{'commit': commit}]}}}}})
        if args[:2] == ('pr', 'merge'):
            self.merges.append(args)
            if self.stack:
                return subprocess.CompletedProcess(args, 1, '', 'GraphQL: This pull request is part of a stack '
                                                   'and must be merged using the asynchronous merge REST API.')
            return ok()
        if args[:3] == ('api', '-X', 'PUT'):
            self.merges.append(args)
            if self.put_rc:
                return subprocess.CompletedProcess(args, 1, '', 'HTTP 409: a merge request is enqueued')
            return ok(self.put)
        if args[:2] == ('api', 'repos/o/r/pulls/1/merge-async/u1'):
            self.polls += 1
            if self.poll_rc and self.poll_rc.pop(0):
                return subprocess.CompletedProcess(args, 1, '', 'HTTP 502: Bad Gateway')
            return ok(self.async_states[min(self.polls, len(self.async_states)) - 1])
        if args[:2] == ('pr', 'list'):
            # The PR below, while GitHub has not yet set the base to main.
            self.lists = getattr(self, 'lists', 0) + 1
            answer = self.below.pop(0) if self.below else []
            if answer == 'fail':
                return subprocess.CompletedProcess(args, 1, '', 'HTTP 502')
            return ok(answer)
        path = next(a for a in args[1:] if a.startswith('repos/'))
        above = any('.merged_at' in a for a in args)
        if path.startswith('repos/o/r/pulls/') and not above:
            return ok({'sha': self.rest_head, 'branch': self.branch, 'own': self.own, 'stack': self.in_stack})
        if path.startswith('repos/o/r/pulls?state=open&'):
            self.asked = path
            if self.users is None:
                return subprocess.CompletedProcess(args, 1, '', 'HTTP 502')
            return ok(*({'number': n, 'stack': s} for n, s in self.users))
        if path.startswith('repos/o/r/git/matching-refs/heads/'):
            there = self.refs[min(self.reads, len(self.refs) - 1)]
            self.reads += 1
            if there is None:
                return subprocess.CompletedProcess(args, 1, '', 'HTTP 502')
            # The answer also has the branches whose names only start with the name.
            return ok(*({'ref': f'refs/heads/{b}'} for b in [self.branch] * there + [self.branch + '-2']))
        if above:
            assert self.merges, 'the PR above is read after the merge'
            # A value of above can also be {number: answer}, for PRs with different states.
            answer = self.above[min(self.reads, len(self.above)) - 1]
            if isinstance(answer, dict):
                answer = answer[int(path.rsplit('/', 1)[1])]
            if answer is None:
                return subprocess.CompletedProcess(args, 1, '', 'HTTP 502')
            return ok(dict(zip(('state', 'merged', 'base'), answer)))
        if path.startswith(f'repos/o/r/commits/{HEAD}/check-runs'):
            return ok(*({'name': n, 'status': st.lower(), 'conclusion': c and c.lower(), 'details_url': '',
                         'suite': i[0] + 1000 if i else 1} for n, st, c, *i in self.rest_runs))
        if path.startswith(f'repos/o/r/commits/{HEAD}/status'):
            return ok(*({'context': n, 'state': st, 'target_url': ''} for n, st in self.statuses))
        if path.startswith(f'repos/o/r/actions/runs?head_sha={HEAD}'):
            if self.runs is not None:
                return ok(*({'id': i, 'name': w, 'workflow': w, 'event': e, 'suite': i + 1000, 'link': '',
                             'status': 'completed' if c else 'queued', 'conclusion': c and c.lower()}
                            for i, w, e, c in self.runs))
            return ok(*({'id': i, 'name': 'CI', 'workflow': i, 'event': 'pull_request', 'suite': 1,
                         'link': '', 'status': st, 'conclusion': 'success' if st == 'completed' else None}
                        for i, st in enumerate(self.workflows)))
        raise AssertionError(f'unexpected gh call: {args}')


GREEN = [('CI / Changes', 'COMPLETED', 'SUCCESS'), ('CI / Arch', 'COMPLETED', 'SUCCESS'),
         ('CI / Lint', 'COMPLETED', 'SUCCESS'), ('CI / Nix (x86_64-linux)', 'COMPLETED', 'SUCCESS')]


class BeforeMerge(unittest.TestCase):
    """--merge reads the head commit again through the REST API, and merges only on a full pass. Afterglow#202
    merged while two Nix checks of its head still ran."""

    def merge(self, fake):
        out = io.StringIO()
        argv = ['pr-wait', '--merge', '--interval', '0', '--timeout', '0', 'o/r#1']
        with mock.patch.object(pw, 'gh', fake), mock.patch.object(pw, 'stale_copy', return_value=None), \
                mock.patch.object(pw.time, 'sleep'), mock.patch.object(sys, 'argv', argv), \
                contextlib.redirect_stdout(out):
            code = pw.main()
        return code, out.getvalue()

    def assert_waits(self, fake, why):
        code, out = self.merge(fake)
        self.assertEqual(fake.merges, [], out)
        self.assertEqual(code, pw.EXIT['timeout'], out)
        self.assertIn(why, out)

    def test_rest_shows_a_running_check(self):
        running = GREEN + [('CI / Nix (aarch64-linux)', 'IN_PROGRESS', None)]
        self.assert_waits(FakeGitHub(GREEN, rest_runs=running), 'checks still run in the REST answer')

    def test_a_concluded_check_with_a_stale_status_passed(self):
        # phosphor-libs#82: the App names job ended with every step done, a conclusion and a
        # completed_at, but GitHub left its status at in_progress. The conclusion is the result.
        stale = GREEN + [('App names', 'IN_PROGRESS', 'SUCCESS')]
        fake = FakeGitHub(stale, rest_runs=stale)
        code, out = self.merge(fake)
        self.assertEqual((code, len(fake.merges)), (0, 1), out)

    def test_a_concluded_failure_with_a_stale_status_fails(self):
        stale = GREEN + [('App names', 'IN_PROGRESS', 'FAILURE')]
        fake = FakeGitHub(GREEN, rest_runs=stale)
        code, out = self.merge(fake)
        self.assertEqual((fake.merges, code), ([], pw.EXIT['failed']), out)

    def test_rest_shows_a_failed_check(self):
        failed = GREEN + [('CI / Nix (aarch64-linux)', 'COMPLETED', 'FAILURE')]
        fake = FakeGitHub(GREEN, rest_runs=failed)
        code, out = self.merge(fake)
        self.assertEqual((fake.merges, code), ([], pw.EXIT['failed']), out)

    def test_head_mismatch(self):
        self.assert_waits(FakeGitHub(GREEN, rest_head='f' * 40), 'the head moved')
        self.assert_waits(FakeGitHub(GREEN, checked='e' * 40), 'not of the head')

    def test_fewer_checks_than_seen(self):
        # GraphQL counted six checks for the head. REST gives four.
        self.assert_waits(FakeGitHub(GREEN, total=6), 'but 6 were seen')

    def test_a_pending_commit_status(self):
        self.assert_waits(FakeGitHub(GREEN, statuses=[('ci/x', 'pending')]), 'checks still run')

    def test_workflow_run_not_completed(self):
        self.assert_waits(FakeGitHub(GREEN, workflows=('completed', 'in_progress')),
                          'checks still run in the REST answer: CI (run 1)')

    def test_a_workflow_run_with_a_conclusion_that_is_not_completed(self):
        fake = FakeGitHub(GREEN)
        inner = fake.__call__

        def stale(*args):
            r = inner(*args)
            if any('/actions/runs?' in a for a in args):
                r.stdout = r.stdout.replace('"status": "completed"', '"status": "in_progress"')
            return r
        stale.merges = fake.merges
        self.assert_waits(stale, 'workflow runs are not completed')

    def wait_with(self, change, merge=True, always=False, fake=None, options=('--timeout', '1')):
        """(exit code, output, GraphQL reads, merges) of a wait whose first GraphQL answer (or each) goes
        through change(data, pull_request, commit)."""
        fake, reads = fake or FakeGitHub(GREEN), []

        def changed(*args):
            r = fake(*args)
            if args[:2] == ('api', 'graphql'):
                reads.append(args)
                if always or len(reads) == 1:
                    answer = json.loads(r.stdout)
                    pull = answer['data']['repository']['pullRequest']
                    change(answer, pull, pull['commits']['nodes'][0]['commit'])
                    r.stdout = json.dumps(answer)
            return r

        out = io.StringIO()
        argv = ['pr-wait', *(['--merge'] if merge else []), '--interval', '0', *options, 'o/r#1']
        with mock.patch.object(pw, 'gh', changed), mock.patch.object(pw, 'stale_copy', return_value=None), \
                mock.patch.object(pw, 'failed_log', return_value=''), \
                mock.patch.object(pw.time, 'sleep'), mock.patch.object(sys, 'argv', argv), \
                contextlib.redirect_stdout(out):
            code = pw.main()
        return code, out.getvalue(), len(reads), len(fake.merges)

    def test_a_null_in_the_lists_of_checks_is_pending(self):
        changes = {
            'suite': lambda a, p, c: c['checkSuites']['nodes'].append(None),
            'suite list': lambda a, p, c: c['checkSuites'].update(nodes=None),
            'suites': lambda a, p, c: c.update(checkSuites=None),
            'check': lambda a, p, c: c['statusCheckRollup']['contexts']['nodes'].append(None),
            'check list': lambda a, p, c: c['statusCheckRollup']['contexts'].update(nodes=None),
            'checks': lambda a, p, c: c['statusCheckRollup'].update(contexts=None)}
        for name, change in changes.items():
            for merge in (True, False):
                with self.subTest(name, merge=merge):
                    code, out, reads, merges = self.wait_with(change, merge)
                    self.assertIn(pw.UNREAD, out)
                    self.assertEqual((code, reads, merges), (0, 2, int(merge)), out)

    def test_a_null_above_the_checks_is_read_again(self):
        changes = {
            'data': lambda a, p, c: a.update(data=None),
            'viewer': lambda a, p, c: a['data'].update(viewer=None),
            'repository': lambda a, p, c: a['data'].update(repository=None),
            'pull request': lambda a, p, c: a['data']['repository'].update(pullRequest=None),
            'commits': lambda a, p, c: p.update(commits=None),
            'commit node': lambda a, p, c: p['commits'].update(nodes=[None]),
            'commit': lambda a, p, c: p['commits']['nodes'][0].update(commit=None)}
        for name, change in changes.items():
            with self.subTest(name):
                code, out, reads, merges = self.wait_with(change)
                self.assertIn('its answer is not complete', out)
                self.assertEqual((code, reads, merges), (0, 2, 1), out)

    def test_a_final_state_shows_with_a_null_suite(self):
        def null_suite(pull=None, check=None):
            def change(answer, p, commit):
                commit['checkSuites']['nodes'].append(None)
                p.update(pull or {})
                commit['statusCheckRollup']['contexts']['nodes'][0].update(check or {})
            return change
        for change, code in ((null_suite({'state': 'MERGED'}), 0), (null_suite({'state': 'CLOSED'}), 2),
                             (null_suite({'mergeable': 'CONFLICTING'}), 2), (null_suite(check={'conclusion': 'FAILURE'}), 1)):
            got, out, reads, merges = self.wait_with(change, always=True)
            self.assertEqual((got, reads, merges), (code, 1, 0), out)

    def test_a_canceled_run_waits_while_a_suite_is_missing(self):
        # Run 2 replaced run 1, and the first answer does not give the suite of run 2.
        changes = {'suite': lambda a, p, c: c['checkSuites'].update(
                       nodes=[None if n['databaseId'] == 1002 else n for n in c['checkSuites']['nodes']]),
                   'suites': lambda a, p, c: c.update(checkSuites=None)}
        checks = [('CI / Arch', 'COMPLETED', 'CANCELLED', 1), ('CI / Arch', 'COMPLETED', 'SUCCESS', 2)]
        runs = [(1, 'CI', 'pull_request', 'CANCELLED'), (2, 'CI', 'pull_request', 'SUCCESS')]
        for name, change in changes.items():
            with self.subTest(name):
                code, out, reads, merges = self.wait_with(change, fake=FakeGitHub(checks, runs=runs))
                self.assertEqual((code, reads, merges), (0, 2, 1), out)

    def test_a_null_suite_is_no_check_in_a_repository_without_pull_request_ci(self):
        def change(answer, p, commit):
            commit['checkSuites']['nodes'].append(None)
        clock = iter(range(0, 100000, 10))
        with mock.patch.object(pw, 'repo_has_pr_ci', return_value=False), \
                mock.patch.object(pw.time, 'monotonic', lambda: next(clock)):
            code, out, reads, merges = self.wait_with(change, merge=False, fake=FakeGitHub([]),
                                                      options=('--no-checks', '50', '--timeout', '2000'))
        self.assertIn('no-checks', out)
        self.assertEqual((code, merges), (0, 0), out)
        self.assertLess(reads, 10)

    def test_merges_the_checked_head(self):
        fake = FakeGitHub(GREEN)
        code, out = self.merge(fake)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(fake.merges), 1, out)
        self.assertEqual(fake.merges[0][-2:], ('--match-head-commit', HEAD))
        # The log shows what the merge was made on.
        self.assertIn('merging 2c09cab on these checks:\n    CI / Changes: SUCCESS', out)

    def test_the_last_line_names_the_merged_head(self):
        # A commit that comes after the merge is not in main (phosphor-components#107).
        code, out = self.merge(FakeGitHub(GREEN))
        self.assertIn(f'r#1: merged at {HEAD}\n', out)
        self.assertTrue(out.splitlines()[-1].endswith(f' done: r#1 merged at {HEAD}'), out)

    def test_the_head_of_a_merge_by_someone_else(self):
        fake = FakeGitHub(GREEN)
        with mock.patch.object(pw, 'classify', return_value='merged'):
            code, out = self.merge(fake)
        self.assertEqual((code, fake.merges), (0, []), out)
        self.assertIn('merged on GitHub, not by this run', out)
        self.assertTrue(out.splitlines()[-1].endswith(f' done: r#1 merged at {HEAD}'), out)


class BaseOfAnotherPr(unittest.TestCase):
    """An explicit delete of its base branch can close an open PR (phosphor-components#126, Lambent#73)."""

    merge = BeforeMerge.merge

    def test_a_branch_that_no_pr_uses_is_deleted(self):
        fake = FakeGitHub(GREEN)
        code, out = self.merge(fake)
        self.assertEqual(code, 0, out)
        self.assertIn('--delete-branch', fake.merges[0])

    def test_github_changes_the_base_of_the_pr_above(self):
        # The first read is before the change.
        fake = FakeGitHub(GREEN, users=[(7, None)], refs=[True, False],
                          above=[('open', False, 'topic'), ('open', False, 'main')])
        code, out = self.merge(fake)
        self.assertEqual((code, len(fake.merges), fake.reads), (0, 1, 3), out)
        self.assertNotIn('--delete-branch', fake.merges[0])
        self.assertEqual(fake.merges[0][-2:], ('--match-head-commit', HEAD))
        self.assertIn('does not delete the branch topic, because it is the base of r#7', out)
        self.assertNotIn('WARNING', out)
        self.assertTrue(out.endswith(f' done: r#1 merged at {HEAD}\n'), out)

    def assert_repair(self, fake, reason, *commands, need='repair'):
        code, out = self.merge(fake)
        self.assertEqual((code, len(fake.merges)), (5, 1), out)
        self.assertIn(f'WARNING: r#1 is merged, but r#7 needs a {need}: {reason}\n', out)
        # The block holds these commands and no other.
        self.assertRegex(out, re.escape('Run:\n' + ''.join(f'    {c}\n' for c in commands)) + r'\d\d:')
        self.assertIn(f'r#1: merged at {HEAD}\n', out)
        self.assertTrue(out.endswith(f' done: r#1 merged at {HEAD} (repair r#7)\n'), out)

    DELETE = '# Only when each base is changed: gh api repos/o/r/git/refs/heads/topic -X DELETE'
    RESTORE = f'gh api repos/o/r/git/refs -f ref=refs/heads/topic -f sha={HEAD}'
    REOPEN = 'gh pr reopen 7 -R o/r'
    EDIT = 'gh pr edit 7 -R o/r --base main'

    def test_a_closed_pr_above(self):
        self.assert_repair(FakeGitHub(GREEN, users=[(7, None)], above=[('closed', False, 'topic')]),
                           'it is closed, and its base is still topic', self.RESTORE, self.REOPEN, self.EDIT,
                           self.DELETE)

    def test_a_closed_pr_above_while_the_branch_is_there(self):
        self.assert_repair(FakeGitHub(GREEN, users=[(7, None)], above=[('closed', False, 'topic')], refs=[True]),
                           'it is closed, and its base is still topic', self.REOPEN, self.EDIT)

    def test_a_pr_above_that_closes_after_the_change_of_its_base(self):
        # Phosphor#111 closed one second after GitHub changed its base.
        self.assert_repair(FakeGitHub(GREEN, users=[(7, None)],
                                      above=[('open', False, 'main'), ('closed', False, 'main')]),
                           'GitHub closed it', self.REOPEN)

    def test_a_pr_above_that_keeps_the_deleted_base(self):
        fake = FakeGitHub(GREEN, users=[(7, None)], above=[('open', False, 'topic')])
        self.assert_repair(fake, 'its base is still the deleted branch topic', self.EDIT)
        self.assertEqual(fake.reads, pw.ABOVE_READS)

    def test_the_repair_names_the_base_of_the_merged_pr(self):
        code, out = self.merge(FakeGitHub(GREEN, users=[(7, None)], base='v0.3', above=[('open', False, 'topic')]))
        self.assertIn('gh pr edit 7 -R o/r --base v0.3\n', out)

    def test_a_pr_above_that_github_does_not_give(self):
        for answers in ({'above': [None]}, {'above': [('open', False, 'topic')], 'refs': [None]}):
            self.assert_repair(FakeGitHub(GREEN, users=[(7, None)], **answers),
                               'GitHub did not give its state', 'gh pr view 7 -R o/r', need='check')

    def test_the_merge_shows_before_the_reads_of_the_pr_above(self):
        _, out = self.merge(FakeGitHub(GREEN, users=[(7, None)], above=[('closed', False, 'topic')]))
        self.assertLess(out.index(f'r#1: merged at {HEAD}'), out.index('WARNING'))

    def test_the_repair_quotes_the_name_of_the_branch(self):
        _, out = self.merge(FakeGitHub(GREEN, users=[(7, None)], branch='a;b', above=[('closed', False, 'a;b')]))
        self.assertIn("-f ref='refs/heads/a;b' -f sha=", out)

    def test_two_prs_above_with_different_states(self):
        fake = FakeGitHub(GREEN, users=[(7, None), (8, None), (9, None)],
                          above=[{7: ('closed', False, 'topic'), 8: ('open', False, 'main'),
                                  9: ('closed', False, 'topic')}])
        code, out = self.merge(fake)
        self.assertEqual(code, 5, out)
        self.assertIn('Run:\n' + ''.join(f'    {c}\n' for c in (
            self.RESTORE, self.REOPEN, self.EDIT, self.REOPEN.replace('7', '9'), self.EDIT.replace('7', '9'),
            self.DELETE)), out)
        self.assertTrue(out.endswith('(repair r#7, r#9)\n'), out)

    def run_two(self, above, *options, number=7):
        """A run of r#1 and another PR. Returns (code, output, [(results in the state file, reads above)])."""
        fake, results = FakeGitHub(GREEN, users=[(7, None)], above=above), []
        write = pw.StateFile.write

        def record(state_file, result):
            results.append((dict(result), fake.reads))
            return write(state_file, result)

        with mock.patch.object(pw.StateFile, 'write', record):
            code, out = self.main(fake, *options, *([] if 'o/r#1' in options else ['o/r#1']), f'o/r#{number}')
        return code, out, results

    def test_a_broken_pr_above_in_the_same_run_ends_it(self):
        for state in ('open', 'closed'):
            for options in ((), ('--in-order',)):
                code, out, results = self.run_two([(state, False, 'topic')], *options)
                self.assertEqual(code, 5, out)
                self.assertTrue(out.endswith(f' done: r#1 merged at {HEAD} (repair r#7), r#7 stopped\n'), out)
                # The state file has the merge before the first read of the PR above.
                self.assertIn(({('o', 'r', 1): 'merged'}, 0), results)

    def test_a_broken_pr_above_with_keep_going(self):
        code, out, _ = self.run_two([('closed', False, 'topic')], '--keep-going')
        self.assertEqual(code, 5, out)
        self.assertTrue(out.endswith('(repair r#7), r#7 stopped\n'), out)

    def test_a_broken_pr_above_stops_the_other_prs_too(self):
        for options, other in (((), 'r#2 stopped'), (('--keep-going',), f'r#2 merged at {HEAD}')):
            code, out, _ = self.run_two([('closed', False, 'topic')], *options, 'o/r#1', 'o/r#7', number=2)
            self.assertEqual(code, 5, out)
            self.assertIn(f'r#7 stopped, {other}', out)

    def test_a_pr_above_that_merges_later_in_the_run_needs_no_check(self):
        code, out, _ = self.run_two([None])
        self.assertIn('r#7 needs a check: GitHub did not give its state', out)
        self.assertEqual(code, 0, out)
        self.assertTrue(out.endswith(f' done: r#1 merged at {HEAD}, r#7 merged at {HEAD}\n'), out)

    def test_a_broken_pr_above_outside_the_run_does_not_end_it(self):
        code, out, _ = self.run_two([('closed', False, 'topic')], number=2)
        self.assertEqual(code, 5, out)
        self.assertIn(f'r#2 merged at {HEAD}', out)

    def test_another_bad_result_sets_the_exit_code(self):
        fake = FakeGitHub(GREEN, users=[(7, None)], above=[('closed', False, 'topic')])
        merge = pw.merge_pr
        with mock.patch.object(pw, 'merge_pr', lambda o, r, n, *a, **k:
                               merge(o, r, n, *a, **k) if n == 1 else (False, ['no'])):
            code, out = self.main(fake, 'o/r#1', 'o/r#2')
        self.assertEqual(code, 2, out)
        self.assertIn('(repair r#7), r#2 unmergeable', out)

    def test_a_repository_that_keeps_the_branch(self):
        fake = FakeGitHub(GREEN, users=[(7, None)], above=[('open', False, 'topic')], refs=[True])
        code, out = self.merge(fake)
        self.assertEqual((code, fake.reads), (0, pw.ABOVE_READS), out)
        self.assertIn(' r#7: its base is still topic, which GitHub did not delete\n', out)
        self.assertNotIn('WARNING', out)
        self.assertNotIn('repair', out)

    def test_a_pr_above_that_someone_merged(self):
        code, out = self.merge(FakeGitHub(GREEN, users=[(7, None)], above=[('closed', True, 'topic')]))
        self.assertEqual(code, 0, out)

    def test_a_refused_merge_reads_no_pr_above(self):
        fake = FakeGitHub(GREEN, users=[(7, None)])
        with mock.patch.object(pw, 'merge_pr', return_value=(False, ['no'])):
            code, out = self.merge(fake)
        self.assertEqual((code, fake.reads), (2, 0), out)

    def test_the_next_pr_of_the_stack_does_not_count(self):
        fake = FakeGitHub(GREEN, stack=True, in_stack=4, users=[(7, 4)])
        code, out = self.merge(fake)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(fake.merges), 2)

    def test_a_pr_outside_the_stack_counts(self):
        fake = FakeGitHub(GREEN, stack=True, in_stack=4, users=[(7, 4), (8, None), (9, 5)])
        code, out = self.merge(fake)
        self.assertEqual((code, len(fake.merges)), (0, 2), out)
        self.assertNotIn('--delete-branch', fake.merges[0])
        self.assertIn('is the base of r#8, r#9\n', out)

    def main(self, fake, *options):
        out = io.StringIO()
        argv = ['pr-wait', '--merge', '--interval', '0', '--timeout', '0', *options]
        with mock.patch.object(pw, 'gh', fake), mock.patch.object(pw, 'stale_copy', return_value=None), \
                mock.patch.object(pw, 'repo_has_pr_ci', return_value=False), \
                mock.patch.object(pw.time, 'sleep'), mock.patch.object(sys, 'argv', argv), \
                contextlib.redirect_stdout(out):
            code = pw.main()
        return code, out.getvalue()

    def test_a_pr_with_no_checks(self):
        fake = FakeGitHub([], users=[(7, None)], workflows=())
        code, out = self.main(fake, '--no-checks=-1', 'o/r#1')
        self.assertEqual((code, len(fake.merges)), (0, 1), out)
        self.assertIn('is the base of r#7', out)

    def test_a_branch_of_a_fork_is_no_base(self):
        fake = FakeGitHub(GREEN, own=False, users=[(7, None)])
        code, out = self.merge(fake)
        self.assertEqual(code, 0, out)
        self.assertFalse(hasattr(fake, 'asked'))

    def test_the_name_of_the_branch_is_quoted(self):
        fake = FakeGitHub(GREEN, branch='fix/a&b')
        self.merge(fake)
        self.assertTrue(fake.asked.endswith('&base=fix%2Fa%26b'), fake.asked)

    def test_waits_when_github_does_not_answer(self):
        fake = FakeGitHub(GREEN, users=None)
        code, out = self.merge(fake)
        self.assertEqual((code, fake.merges), (3, []), out)
        self.assertIn('could not check whether an open PR has its branch as its base', out)


class ReplacedRun(unittest.TestCase):
    """Two runs of one workflow for one commit: the concurrency group cancels one of them, and GitHub keeps
    its canceled check runs beside those of the other run. Phosphor#120 "failed" while its other run was queued."""

    OLD = [('CI / Pins', 'COMPLETED', 'CANCELLED', 1), ('CI / Nix (${{ matrix.system }})', 'COMPLETED', 'CANCELLED', 1)]
    LINT = [('Lint / Lint', 'COMPLETED', 'SUCCESS', 9)]
    CANCELED = (1, 'CI', 'pull_request', 'CANCELLED')

    def wait(self, checks, runs, merge, rest=None):
        fake = FakeGitHub(checks, runs=runs, rest_runs=rest)
        out = io.StringIO()
        argv = ['pr-wait', *(['--merge'] if merge else []), '--interval', '0', '--timeout', '0', 'o/r#1']
        with mock.patch.object(pw, 'gh', fake), mock.patch.object(pw, 'stale_copy', return_value=None), \
                mock.patch.object(pw.time, 'sleep'), mock.patch.object(pw, 'failed_log', return_value=''), \
                mock.patch.object(sys, 'argv', argv), \
                contextlib.redirect_stdout(out):
            code = pw.main()
        return code, len(fake.merges), out.getvalue()

    def assert_result(self, checks, runs, result):
        """The same result with --merge, without it, and when only the REST answer has the canceled checks."""
        code, _, out = self.wait(checks, runs, merge=False)
        self.assertEqual(code, pw.EXIT[result], out)
        merges = int(result == 'passed')
        code, merged, out = self.wait(checks, runs, merge=True)
        self.assertEqual((code, merged), (pw.EXIT[result], merges), out)
        with mock.patch.object(pw, 'fetch', return_value=(
                dict(pr(), mine=True, headRefOid=HEAD, checked=HEAD), [('Lint / Lint', 'SUCCESS', '')])):
            code, merged, out = self.wait(checks, runs, merge=True)
        self.assertEqual((code, merged), (pw.EXIT[result], merges), out)

    def test_newer_run_pending(self):
        new = [('CI / Pins', 'COMPLETED', 'SUCCESS', 2), ('CI / Nix (x86_64-linux)', 'QUEUED', None, 2)]
        self.assert_result(self.OLD + new, [self.CANCELED, (2, 'CI', 'pull_request', None)], 'timeout')

    def test_newer_run_green(self):
        new = [('CI / Pins', 'COMPLETED', 'SUCCESS', 2), ('CI / Nix (x86_64-linux)', 'COMPLETED', 'SUCCESS', 2)]
        self.assert_result(self.OLD + new, [self.CANCELED, (2, 'CI', 'pull_request', 'SUCCESS')], 'passed')

    def test_one_of_three_runs_is_not_canceled(self):
        new = [('CI / Pins', 'COMPLETED', 'CANCELLED', 2), ('CI / Pins', 'COMPLETED', 'SUCCESS', 3)]
        self.assert_result(self.OLD + new, [(3, 'CI', 'pull_request', 'SUCCESS'), self.CANCELED,
                                            (2, 'CI', 'pull_request', 'CANCELLED')], 'passed')

    def test_canceled_with_no_other_run(self):
        self.assert_result(self.OLD + self.LINT, [self.CANCELED, (9, 'Lint', 'pull_request', 'SUCCESS')], 'failed')

    def test_the_run_with_the_higher_id_is_canceled(self):
        # Phosphor#121 at da6a8444: both runs started in the same second, and GitHub canceled the higher ID.
        low, high = 51399140877, 51399141344
        checks = [('CI / Pins', 'COMPLETED', 'CANCELLED', high), ('CI / Changes', 'COMPLETED', 'SUCCESS', low)]
        for conclusion, result in (('SUCCESS', 'passed'), (None, 'timeout'), ('FAILURE', 'failed')):
            runs = [(low, 'CI', 'pull_request', conclusion), (high, 'CI', 'pull_request', 'CANCELLED')]
            self.assert_result(checks, runs, result)
            # The same when the canceled run has no check.
            self.assert_result(checks[1:], runs, result)

    def test_a_run_does_not_replace_itself(self):
        for conclusion in (None, 'SUCCESS'):
            self.assert_result(self.OLD + self.LINT, [(1, 'CI', 'pull_request', conclusion),
                                                      (9, 'Lint', 'pull_request', 'SUCCESS')], 'failed')

    def test_each_run_is_canceled(self):
        runs = [self.CANCELED, (2, 'CI', 'pull_request', 'CANCELLED')]
        self.assert_result(self.OLD + self.LINT + [('CI / Pins', 'COMPLETED', 'CANCELLED', 2)],
                           runs + [(9, 'Lint', 'pull_request', 'SUCCESS')], 'failed')

    def test_a_skipped_run_replaces_no_run(self):
        # A skipped run tested nothing.
        self.assert_result(self.OLD + [('CI / Pins', 'COMPLETED', 'SKIPPED', 2)],
                           [self.CANCELED, (2, 'CI', 'pull_request', 'SKIPPED')], 'failed')

    def test_a_run_that_github_cancels_now(self):
        # A check is canceled already, and the run has no conclusion yet.
        self.assert_result(self.OLD, [(1, 'CI', 'pull_request', None), (2, 'CI', 'pull_request', None)], 'timeout')

    def test_a_failure_in_the_newer_run(self):
        new = [('CI / Pins', 'COMPLETED', 'FAILURE', 2), ('CI / Lint', 'QUEUED', None, 2)]
        self.assert_result(self.OLD + new, [self.CANCELED, (2, 'CI', 'pull_request', None)], 'failed')

    def test_a_failure_in_the_canceled_run(self):
        for conclusion in ('FAILURE', 'TIMED_OUT'):
            checks = self.OLD + [('CI / Lint', 'COMPLETED', conclusion, 1), ('CI / Pins', 'COMPLETED', 'SUCCESS', 2)]
            self.assert_result(checks, [self.CANCELED, (2, 'CI', 'pull_request', 'SUCCESS')], 'failed')

    def test_another_run_of_another_workflow_or_event(self):
        for workflow, event in (('Lint', 'pull_request'), ('CI', 'push')):
            self.assert_result(self.OLD + self.LINT, [self.CANCELED, (9, workflow, event, 'SUCCESS')], 'failed')

    def test_newer_run_with_no_or_few_checks_yet(self):
        # The green checks are not all of them: the newer run has more to start.
        runs = [self.CANCELED, (2, 'CI', 'pull_request', None), (9, 'Lint', 'pull_request', 'SUCCESS')]
        self.assert_result(self.OLD, runs, 'timeout')
        self.assert_result(self.OLD + self.LINT, runs, 'timeout')
        self.assert_result(self.OLD + self.LINT + [('CI / Pins', 'COMPLETED', 'SUCCESS', 2)], runs, 'timeout')

    def test_newer_run_that_ended_with_no_checks(self):
        runs = [self.CANCELED, (2, 'CI', 'pull_request', 'STARTUP_FAILURE'), (9, 'Lint', 'pull_request', 'SUCCESS')]
        self.assert_result(self.OLD + self.LINT, runs, 'failed')

    def test_a_canceled_run_with_no_checks(self):
        # The concurrency group can cancel the older run before it has a check. Only the runs then show it.
        lint = (9, 'Lint', 'pull_request', 'SUCCESS')
        first = [('CI / Pins', 'COMPLETED', 'SUCCESS', 2)]
        self.assert_result(self.LINT, [self.CANCELED, lint], 'failed')
        for conclusion, result in ((None, 'timeout'), ('STARTUP_FAILURE', 'failed'), ('CANCELLED', 'failed')):
            runs = [self.CANCELED, (2, 'CI', 'pull_request', conclusion), lint]
            self.assert_result(self.LINT, runs, result)
        runs = [self.CANCELED, (2, 'CI', 'pull_request', None), lint]
        self.assert_result(self.LINT + first, runs, 'timeout')
        # The entry of the newer run is not a check of the commit: the count of checks still agrees.
        runs = [self.CANCELED, (2, 'CI', 'pull_request', 'SUCCESS'), lint]
        self.assert_result(self.LINT + first, runs, 'passed')

    def test_a_replaced_run_with_no_checks_that_was_not_canceled(self):
        new = [('CI / Pins', 'COMPLETED', 'SUCCESS', 2)]
        for conclusion, result in ((None, 'timeout'), ('STARTUP_FAILURE', 'failed')):
            runs = [(1, 'CI', 'pull_request', conclusion), (2, 'CI', 'pull_request', 'SUCCESS')]
            self.assert_result(new, runs, result)

    def test_the_conclusion_of_a_run_counts_when_its_checks_passed(self):
        # A run can end, or still have jobs to start, when each check that it has so far passed.
        one = [('CI / Changes', 'COMPLETED', 'SUCCESS', 1)]
        for conclusion, result in (('CANCELLED', 'failed'), ('FAILURE', 'failed'), (None, 'timeout'),
                                   ('SUCCESS', 'passed')):
            self.assert_result(one, [(1, 'CI', 'pull_request', conclusion)], result)
        two = one + [('CI / Changes', 'COMPLETED', 'SUCCESS', 2)]
        for conclusion, result in (('TIMED_OUT', 'failed'), (None, 'timeout'), ('CANCELLED', 'passed')):
            self.assert_result(two, [(1, 'CI', 'pull_request', conclusion), (2, 'CI', 'pull_request', 'SUCCESS')],
                               result)

    def test_the_entry_of_a_run_is_not_in_the_check_count(self):
        # Round 1 waits for a late commit status of the REST answer. Round 2 merges.
        fake = FakeGitHub(self.LINT + [('CI / Pins', 'COMPLETED', 'SUCCESS', 2)], statuses=[('ci/x', 'pending')],
                          runs=[self.CANCELED, (2, 'CI', 'pull_request', 'SUCCESS'),
                                (9, 'Lint', 'pull_request', 'SUCCESS')])

        def sleep(seconds):
            fake.statuses = [('ci/x', 'success')]
        out = io.StringIO()
        with mock.patch.object(pw, 'gh', fake), mock.patch.object(pw, 'stale_copy', return_value=None), \
                mock.patch.object(pw.time, 'sleep', sleep), contextlib.redirect_stdout(out), \
                mock.patch.object(sys, 'argv', ['pr-wait', '--merge', '--interval', '0', '--timeout', '5', 'o/r#1']):
            code = pw.main()
        self.assertEqual((code, len(fake.merges)), (0, 1), out.getvalue())

    def test_rest_gives_fewer_checks_than_seen(self):
        # GraphQL saw four checks, two of them canceled. A REST answer that lacks one of them is not complete.
        new = [('CI / Pins', 'COMPLETED', 'SUCCESS', 2), ('CI / Lint', 'COMPLETED', 'SUCCESS', 2)]
        runs = [self.CANCELED, (2, 'CI', 'pull_request', 'SUCCESS')]
        code, merged, out = self.wait(self.OLD + new, runs, merge=True, rest=self.OLD + new[:1])
        self.assertEqual((code, merged), (pw.EXIT['timeout'], 0), out)
        self.assertIn('REST gives 3 checks, but 4 were seen', out)


class Stack(unittest.TestCase):
    """GitHub refuses the merge API for a PR of a stack (gh stack). pr-wait then merges it through the
    asynchronous merge API, with the checked head and a rebase."""

    def merge(self, fake):
        with mock.patch.object(pw, 'gh', fake), mock.patch.object(pw.time, 'sleep'):
            return pw.merge_pr('o', 'r', 1, HEAD)

    def test_merges_through_the_asynchronous_api(self):
        fake = FakeGitHub(GREEN, stack=True, async_states=({'status': 'queued'}, {'status': 'merged'}))
        self.assertEqual(self.merge(fake), (True, []))
        put = fake.merges[1]
        self.assertIn('repos/o/r/pulls/1/merge-async', put)
        for field in ('merge_method=rebase', 'merge_action=direct_merge', f'sha={HEAD}'):
            self.assertIn(field, put)
        self.assertEqual(fake.polls, 2)

    def test_merged_already(self):
        fake = FakeGitHub(GREEN, stack=True, put={'status': 'merged'})
        self.assertEqual(self.merge(fake), (True, []))
        self.assertEqual(fake.polls, 0)

    def test_an_answer_with_no_request(self):
        ok, why = self.merge(FakeGitHub(GREEN, stack=True, put={}))
        self.assertFalse(ok)
        self.assertIn('no request', why[0])

    def test_the_put_is_refused(self):
        fake = FakeGitHub(GREEN, stack=True, put_rc=1)
        self.assertEqual(self.merge(fake), (False, ['HTTP 409: a merge request is enqueued']))
        self.assertEqual(fake.polls, 0)

    def test_a_failed_poll_is_tried_again(self):
        fake = FakeGitHub(GREEN, stack=True, poll_rc=(1,), async_states=({'status': 'merged'},))
        self.assertEqual(self.merge(fake), (True, []))
        self.assertEqual(fake.polls, 2)

    def test_the_last_error_shows_after_the_wait(self):
        fake = FakeGitHub(GREEN, stack=True, poll_rc=(1,))
        with mock.patch.object(pw, 'ASYNC_WAIT', -1):
            ok, why = self.merge(fake)
        self.assertFalse(ok)
        self.assertIn('HTTP 502', why[0])

    def test_a_refusal_after_a_notice(self):
        fake = FakeGitHub(GREEN, stack=True)
        inner = fake.__call__

        def notice(*args):
            r = inner(*args)
            if args[:2] == ('pr', 'merge'):
                r.stderr = 'A new release of gh is available\n' + r.stderr
            return r
        with mock.patch.object(pw, 'gh', notice), mock.patch.object(pw.time, 'sleep'):
            self.assertEqual(pw.merge_pr('o', 'r', 1, HEAD), (True, []))

    def test_end_to_end(self):
        fake = FakeGitHub(GREEN, stack=True)
        code, out = BeforeMerge.merge(self, fake)
        self.assertEqual(code, 0, out)
        self.assertIn('r#1: merged', out)

    def recent(self, seconds):
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - seconds))

    def test_waits_while_its_base_is_the_branch_of_another_pr(self):
        # The round sees the PR below, merged, before GitHub set the base to main.
        merged = [{'number': 7, 'state': 'MERGED', 'mergedAt': self.recent(30), 'isCrossRepository': False}]
        fake = FakeGitHub(GREEN, stack=True, base='components-61-menus', below=[merged])
        code, out = BeforeMerge.merge(self, fake)
        self.assertEqual(fake.merges, [], out)
        self.assertIn('its base is the branch of #7', out)

    def test_a_pr_to_the_default_branch_does_not_look_for_a_pr_below(self):
        # A fork's PR from its main has the head branch main too.
        old = [{'number': 9, 'state': 'MERGED', 'mergedAt': self.recent(30), 'isCrossRepository': True}]
        fake = FakeGitHub(GREEN, below=[old])
        code, out = BeforeMerge.merge(self, fake)
        self.assertEqual((code, getattr(fake, 'lists', 0)), (0, 0), out)

    def test_old_merged_and_forked_prs_are_not_below(self):
        rows = [{'number': 8, 'state': 'MERGED', 'mergedAt': self.recent(90000), 'isCrossRepository': False},
                {'number': 9, 'state': 'OPEN', 'isCrossRepository': True}]
        fake = FakeGitHub(GREEN, base='v0.2', below=[rows])
        code, out = BeforeMerge.merge(self, fake)
        self.assertEqual(code, 0, out)

    def test_an_unknown_merge_time_waits(self):
        rows = [{'number': 8, 'state': 'MERGED', 'mergedAt': 'bad', 'isCrossRepository': False}]
        fake = FakeGitHub(GREEN, base='v0.2', below=[rows])
        code, out = BeforeMerge.merge(self, fake)
        self.assertEqual(fake.merges, [], out)
        self.assertIn('could not check the base v0.2', out)

    def test_an_unknown_base_waits(self):
        fake = FakeGitHub(GREEN, base='v0.2', below=['fail'])
        code, out = BeforeMerge.merge(self, fake)
        self.assertEqual(fake.merges, [], out)
        self.assertIn('could not check the base v0.2', out)

    def test_a_failed_asynchronous_merge(self):
        fake = FakeGitHub(GREEN, stack=True, async_states=({'status': 'failed', 'details': {'message': 'head moved'}},))
        self.assertEqual(self.merge(fake), (False, ['head moved']))

    def test_no_result_in_time(self):
        fake = FakeGitHub(GREEN, stack=True, async_states=({'status': 'queued'},))
        with mock.patch.object(pw, 'ASYNC_WAIT', -1):
            ok, why = self.merge(fake)
        self.assertFalse(ok)
        self.assertIn('gave no result', why[0])

    def test_another_refusal_is_not_retried(self):
        fake = FakeGitHub(GREEN)
        fake_merge = fake.__call__

        def refuse(*args):
            if args[:2] == ('pr', 'merge'):
                return subprocess.CompletedProcess(args, 1, '', 'Pull request is not mergeable')
            return fake_merge(*args)
        with mock.patch.object(pw, 'gh', refuse):
            self.assertEqual(pw.merge_pr('o', 'r', 1, HEAD), (False, ['Pull request is not mergeable']))


class StaleCopy(unittest.TestCase):
    """A stale main checkout ran an old pr-wait that lacked a fix, and Afterglow#202 merged untested."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                        GIT_COMMITTER_EMAIL='t@t', GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
        self.origin = os.path.join(self.tmp.name, 'origin')
        self.clone = os.path.join(self.tmp.name, 'clone')
        self.git(self.tmp.name, 'init', '-q', '-b', 'main', self.origin)
        self.commit(self.origin, 'tools/pr-wait', 'one')
        self.git(self.tmp.name, 'clone', '-q', self.origin, self.clone)
        self.tool = os.path.join(self.clone, 'tools', 'pr-wait')

    def git(self, cwd, *args):
        subprocess.run(['git', '-C', cwd, *args], check=True, capture_output=True, env=self.env)

    def commit(self, repo, path, text):
        os.makedirs(os.path.dirname(os.path.join(repo, path)), exist_ok=True)
        with open(os.path.join(repo, path), 'w') as f:
            f.write(text)
        self.git(repo, 'add', path)
        self.git(repo, 'commit', '-q', '-m', path)

    def stale(self):
        with mock.patch.dict(os.environ, self.env):
            return pw.stale_copy(self.tool)

    def test_up_to_date(self):
        self.assertIsNone(self.stale())

    def test_another_file_changed(self):
        self.commit(self.origin, 'README.md', 'text')
        self.assertIsNone(self.stale())

    def test_stale_after_a_fetch(self):
        self.commit(self.origin, 'tools/pr-wait', 'two')
        why = self.stale()
        self.assertIsNotNone(why)
        self.assertIn('is stale', why)

    def test_a_branch_on_top_of_main_with_local_changes(self):
        self.commit(self.origin, 'tools/pr-wait', 'two')
        self.git(self.clone, 'pull', '-q', '--ff-only')
        self.git(self.clone, 'switch', '-q', '-c', 'fix')
        self.commit(self.clone, 'tools/pr-wait', 'three')
        with open(self.tool, 'w') as f:
            f.write('four')
        self.assertIsNone(self.stale())

    def test_outside_a_checkout(self):
        self.assertIsNone(pw.stale_copy(os.path.join(self.tmp.name, 'pr-wait')))

    def test_main_stops(self):
        with mock.patch.object(pw, 'stale_copy', return_value='stale'), \
                mock.patch.object(pw, 'fetch', side_effect=AssertionError('a stale copy asked GitHub')), \
                mock.patch.object(sys, 'argv', ['pr-wait', 'o/r#1']), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pw.main(), pw.STALE)

class State(unittest.TestCase):
    """A run keeps a state file and holds a lock on it. A reader ignores a file with no lock."""

    def setUp(self):
        self.dir = pw.state_dir()
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_main(self, fake, argv, sleep=None):
        out = io.StringIO()
        with mock.patch.object(pw, 'gh', fake), mock.patch.object(pw, 'stale_copy', return_value=None), \
                mock.patch.object(pw.time, 'sleep', sleep or (lambda seconds: None)), \
                mock.patch.object(sys, 'argv', ['pr-wait', *argv]), contextlib.redirect_stdout(out):
            code = pw.main()
        return code, out.getvalue()

    def test_the_file_of_a_run(self):
        fake = FakeGitHub([('CI / Arch', 'COMPLETED', 'SUCCESS'), ('CI / Lint', 'IN_PROGRESS', None)])
        seen = []

        def sleep(seconds):
            # Between two rounds: read the file as another process reads it, then let the last check pass.
            if seconds == 7:
                seen.append(pw.read_states())
                fake.graphql = fake.rest_runs = GREEN

        code, out = self.run_main(fake, ['--merge', '--interval', '7', 'o/r#1'], sleep)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(seen[0]), 1)
        run = seen[0][0]
        self.assertEqual((run['pid'], run['merge'], run['in_order']), (os.getpid(), True, False))
        self.assertEqual(run['pid_start'], pw.pid_start(os.getpid()))
        self.assertEqual(run['prs'], [{'pr': 'r#1', 'owner': 'o', 'repo': 'r', 'number': 1, 'head': HEAD,
                                       'checks_passed': 1, 'checks_total': 2, 'result': None,
                                       'waits_for_merge': True}])
        # The run removes its file when it ends.
        self.assertEqual(os.listdir(self.dir), [])
        self.assertEqual(pw.read_states(), [])

    def test_the_result_is_in_the_file_before_the_run_ends(self):
        fake = FakeGitHub(GREEN)
        written = []
        real = pw.StateFile.write

        def write(state_file, result):
            real(state_file, result)
            written.append(pw.read_states())

        with mock.patch.object(pw.StateFile, 'write', write):
            code, out = self.run_main(fake, ['--interval', '0', 'o/r#1'])
        self.assertEqual(code, 0, out)
        last = written[-1][0]['prs'][0]
        self.assertEqual((last['result'], last['checks_passed'], last['checks_total'], last['waits_for_merge']),
                         ('passed', 4, 4, False))
        self.assertFalse(written[-1][0]['merge'])

    def test_the_file_goes_when_the_run_fails(self):
        def broken(*args):
            raise RuntimeError('gh broke')

        with self.assertRaises(RuntimeError):
            self.run_main(broken, ['o/r#1'])
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_state_directory_that_cannot_be_made_does_not_stop_the_wait(self):
        blocker = os.path.join(STATE_HOME, 'a-file')
        with open(blocker, 'w', encoding='utf-8'):
            pass
        err = io.StringIO()
        with mock.patch.dict(os.environ, {'XDG_STATE_HOME': blocker}), contextlib.redirect_stderr(err):
            code, out = self.run_main(FakeGitHub(GREEN), ['--interval', '0', 'o/r#1'])
        self.assertEqual(code, 0, out)
        self.assertIn('r#1: passed', out)
        self.assertIn('no state file', err.getvalue())

    def write_file(self, pid):
        os.makedirs(self.dir, exist_ok=True)
        path = os.path.join(self.dir, f'{pid}.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'pid': pid, 'pid_start': 1, 'since': 1.0, 'updated': 1.0, 'merge': True, 'in_order': False,
                       'prs': [{'pr': 'r#9', 'owner': 'o', 'repo': 'r', 'number': 9, 'head': HEAD,
                                'checks_passed': 0, 'checks_total': 3, 'result': None, 'waits_for_merge': True}]}, f)
        return path

    def test_a_reader_ignores_a_file_with_no_lock(self):
        path = self.write_file(os.getpid())
        self.assertEqual(pw.read_states(), [])
        fd = os.open(path, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertEqual([run['prs'][0]['pr'] for run in pw.read_states()], ['r#9'])
        finally:
            os.close(fd)
        self.assertEqual(pw.read_states(), [])

    def test_a_reader_ignores_a_file_that_is_not_a_state(self):
        os.makedirs(self.dir)
        path = os.path.join(self.dir, f'{os.getpid()}.json')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('{"pid": 1')
        fd = os.open(path, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with mock.patch.object(pw.time, 'sleep'):
                self.assertEqual(pw.read_states(), [])
        finally:
            os.close(fd)

    def test_a_run_removes_the_files_of_dead_runs(self):
        gone = subprocess.Popen(['true'])
        gone.wait()
        dead = self.write_file(gone.pid)
        # The file of a live process stays: its run can be about to lock it.
        live = self.write_file(os.getppid())
        code, out = self.run_main(FakeGitHub(GREEN), ['--interval', '0', 'o/r#1'])
        self.assertEqual(code, 0, out)
        self.assertFalse(os.path.exists(dead))
        self.assertTrue(os.path.exists(live))

    def test_status(self):
        path = self.write_file(os.getpid())
        fd = os.open(path, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            out = io.StringIO()
            with mock.patch.object(sys, 'argv', ['pr-wait', '--status', '--json']), contextlib.redirect_stdout(out):
                self.assertEqual(pw.main(), 0)
            self.assertEqual(json.loads(out.getvalue())['runs'][0]['prs'][0]['checks_total'], 3)
            out = io.StringIO()
            with mock.patch.object(sys, 'argv', ['pr-wait', '--status']), contextlib.redirect_stdout(out):
                self.assertEqual(pw.main(), 0)
            self.assertIn('r#9: waiting, 0/3 checks passed', out.getvalue())
        finally:
            os.close(fd)
        out = io.StringIO()
        with mock.patch.object(sys, 'argv', ['pr-wait', '--status']), contextlib.redirect_stdout(out):
            self.assertEqual(pw.main(), 0)
        self.assertEqual(out.getvalue(), 'no pr-wait runs\n')


if __name__ == '__main__':
    unittest.main()
