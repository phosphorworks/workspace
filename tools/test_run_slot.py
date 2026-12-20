# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests of tools/run-slot: the holder and waiter records, --status and --free.

  python3 -I tools/test_run_slot.py

The lock cases run everywhere: a fake systemd-run on PATH starts the command with no scope. The
scope cases need a user systemd (`systemd-run --user --scope`) and skip without one. Every case
uses a temporary HOME, so it never sees the slots of the machine.
"""

import fcntl
import importlib.machinery
import importlib.util
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
RUN_SLOT = os.path.join(HERE, 'run-slot')
REAL_PATH = os.environ.get('PATH', '/usr/bin:/bin')
loader = importlib.machinery.SourceFileLoader('run_slot', RUN_SLOT)
rs = importlib.util.module_from_spec(importlib.util.spec_from_loader('run_slot', loader))
loader.exec_module(rs)


def has_user_systemd():
    if not shutil.which('systemd-run'):
        return False
    try:
        return subprocess.run(['systemd-run', '--user', '--scope', '--quiet', '--collect', 'true'],
                              capture_output=True, check=False, timeout=30).returncode == 0
    except subprocess.TimeoutExpired:
        return False


USER_SYSTEMD = has_user_systemd()


class Slots(unittest.TestCase):
    fake_scope = True

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='run-slot-test-')
        self.dir = os.path.join(self.home, '.cache', 'phosphor-works-tmp')
        self.procs = []
        self.env = dict(os.environ, HOME=self.home, PHOSPHOR_BUILD_SLOTS='2')
        self.env.pop('RUN_SLOT_HOLDER', None)
        # No case sees the GPUs of the machine. The GPU cases fill this directory.
        self.drm = os.path.join(self.home, 'drm')
        os.makedirs(self.drm)
        self.env['RUN_SLOT_DRM'] = self.drm
        self.env['RUN_SLOT_GPU_PERIOD'] = '0.2'
        if self.fake_scope:
            fake = os.path.join(self.home, 'bin')
            os.makedirs(fake)
            path = os.path.join(fake, 'systemd-run')
            with open(path, 'w', encoding='utf-8') as f:
                # Everything after "--" is the command.
                f.write('#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n')
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
            self.env['PATH'] = fake + os.pathsep + REAL_PATH

    def tearDown(self):
        for proc in self.procs:
            if not self.fake_scope:
                # The scope of a run has the pid of the run in its name: stop what is left of it.
                subprocess.run(['systemctl', '--user', 'stop', f'run-slot-*-{proc.pid}-*.scope'],
                               capture_output=True, check=False, timeout=120)
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=10)
        shutil.rmtree(self.home, ignore_errors=True)

    def start(self, *args, holder=None):
        env = dict(self.env)
        if holder:
            env['RUN_SLOT_HOLDER'] = holder
        proc = subprocess.Popen([sys.executable, '-I', RUN_SLOT, *args], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(proc)
        return proc

    def tool(self, *args):
        return subprocess.run([sys.executable, '-I', RUN_SLOT, *args], env=self.env, capture_output=True,
                              text=True, check=False, timeout=180)

    def status(self):
        result = self.tool('--status', '--json')
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def until(self, test, what, seconds=15):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            state = self.status()
            if test(state):
                return state
            time.sleep(0.1)
        self.fail(f'{what}: {self.status()}')

    def held(self, state):
        return [slot for slot in state['slots'] if slot['state'] == 'held']

    def gpu(self, card, used, total=16 * 2**30):
        """Writes the files of one GPU, as amdgpu shows them in /sys/class/drm."""
        device = os.path.join(self.home, 'devices', f'0000:0{card}:00.0')
        os.makedirs(device, exist_ok=True)
        link = os.path.join(self.drm, f'card{card}')
        os.makedirs(link, exist_ok=True)
        if not os.path.islink(os.path.join(link, 'device')):
            os.symlink(device, os.path.join(link, 'device'))
        for name, value in (('mem_info_vram_used', used), ('mem_info_vram_total', total)):
            # A watcher never reads a file that is half written.
            with open(os.path.join(device, name + '.new'), 'w', encoding='ascii') as f:
                f.write(f'{value}\n')
            os.replace(os.path.join(device, name + '.new'), os.path.join(device, name))


class LockCases(Slots):
    def test_free_at_first(self):
        state = self.status()
        self.assertEqual([slot['state'] for slot in state['slots']], ['free', 'free'])
        self.assertEqual(state['waiters'], [])

    def test_two_holders_and_a_waiter(self):
        one = self.start('sleep', '60', holder='alpha')
        self.until(lambda s: len(self.held(s)) == 1, 'the first run holds no slot')
        two = self.start('sleep', '61', holder='beta')
        state = self.until(lambda s: len(self.held(s)) == 2, 'the second run holds no slot')
        by_pid = {slot['pid']: slot for slot in state['slots']}
        self.assertEqual(by_pid[one.pid]['holder'], 'alpha')
        self.assertEqual(by_pid[one.pid]['command'], ['sleep', '60'])
        self.assertEqual(by_pid[two.pid]['holder'], 'beta')
        self.assertEqual(by_pid[one.pid]['cwd'], os.getcwd())
        self.assertFalse(by_pid[one.pid]['exclusive'])

        three = self.start('sleep', '62', holder='gamma')
        state = self.until(lambda s: len(s['waiters']) == 1, 'the third run is no waiter')
        self.assertEqual(state['waiters'][0]['pid'], three.pid)
        self.assertEqual(state['waiters'][0]['holder'], 'gamma')
        self.assertEqual(state['waiters'][0]['command'], ['sleep', '62'])
        text = self.tool('--status').stdout
        self.assertIn('alpha', text)
        self.assertIn('gamma (pid', text)

        # The waiter takes the slot of a holder that ends, and its waiter file goes.
        wait_file = os.path.join(self.dir, f'wait.{three.pid}.json')
        one.send_signal(signal.SIGTERM)
        state = self.until(lambda s: three.pid in [slot.get('pid') for slot in self.held(s)]
                           and not os.path.exists(wait_file),
                           'the waiter did not take the free slot')
        self.assertEqual(state['waiters'], [])
        self.assertFalse(os.path.exists(wait_file))

    def test_a_dead_waiter_counts_for_nothing(self):
        os.makedirs(self.dir)
        gone = subprocess.Popen(['true'])
        gone.wait()
        path = os.path.join(self.dir, f'wait.{gone.pid}.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'pid': gone.pid, 'pid_start': 1, 'command': ['make'], 'cwd': '/', 'since': 1.0,
                       'holder': 'ghost', 'exclusive': False}, f)
        self.assertEqual(self.status()['waiters'], [])
        # The next run that waits removes the file.
        self.start('sleep', '60')
        self.start('sleep', '60')
        self.until(lambda s: len(self.held(s)) == 2, 'two runs hold no slots')
        self.start('sleep', '60')
        self.until(lambda s: len(s['waiters']) == 1, 'the third run is no waiter')
        self.assertFalse(os.path.exists(path))

    def test_a_waiter_file_with_a_live_pid_and_no_lock_counts_for_nothing(self):
        os.makedirs(self.dir)
        path = os.path.join(self.dir, f'wait.{os.getpid()}.json')
        # The pid and its start time are right, so only the missing lock rejects the record.
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'pid': os.getpid(), 'pid_start': rs.pid_start(os.getpid()), 'command': ['make'],
                       'cwd': '/', 'since': 1.0, 'holder': 'me', 'exclusive': False}, f)
        self.assertEqual(self.status()['waiters'], [])
        fd = os.open(path, os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertEqual([waiter['holder'] for waiter in self.status()['waiters']], ['me'])
        finally:
            os.close(fd)

    def test_a_stale_record_counts_for_nothing(self):
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, 'build.lock'), 'w', encoding='utf-8'):
            pass
        with open(os.path.join(self.dir, 'slot.1.json'), 'w', encoding='utf-8') as f:
            json.dump({'pid': os.getpid(), 'pid_start': 1, 'unit': 'run-slot-1-1-1.scope', 'command': ['make'],
                       'cwd': '/', 'since': 1.0, 'holder': 'old', 'exclusive': False}, f)
        self.assertEqual(self.status()['slots'][0], {'slot': 1, 'state': 'free'})
        self.assertEqual(self.tool('--free', '1').returncode, 0)

    def test_a_reused_pid_does_not_confirm_a_record(self):
        run = self.start('sleep', '60', holder='alpha')
        self.until(lambda s: len(self.held(s)) == 1, 'the run holds no slot')
        path = os.path.join(self.dir, 'slot.1.json')
        with open(path, encoding='utf-8') as f:
            record = json.load(f)
        self.assertEqual(record['pid'], run.pid)
        # The same pid with another start time is another process.
        record['pid_start'] += 1
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(record, f)
        slot = self.status()['slots'][0]
        self.assertEqual(slot['state'], 'unknown')
        self.assertEqual(slot['pid'], run.pid)
        result = self.tool('--free', '1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Nothing stopped', result.stderr)
        self.assertIsNone(run.poll())

    def test_free_with_another_pid_stops_nothing(self):
        run = self.start('sleep', '60')
        self.until(lambda s: len(self.held(s)) == 1, 'the run holds no slot')
        result = self.tool('--free', '1', '--pid', str(run.pid + 100000))
        self.assertEqual(result.returncode, 1)
        self.assertIn('Nothing stopped', result.stderr)
        self.assertIsNone(run.poll())
        self.assertEqual(self.tool('--free', '1', '--pid', 'x').returncode, 2)
        self.assertEqual(self.tool('--free', '1', '--other', '5').returncode, 2)

    def test_a_record_of_another_pid_does_not_confirm(self):
        run = self.start('sleep', '60')
        self.until(lambda s: len(self.held(s)) == 1, 'the run holds no slot')
        path = os.path.join(self.dir, 'slot.1.json')
        with open(path, encoding='utf-8') as f:
            record = json.load(f)
        # A live pid with its right start time, which does not hold the lock.
        record['pid'], record['pid_start'] = os.getpid(), rs.pid_start(os.getpid())
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(record, f)
        self.assertEqual(self.status()['slots'][0]['state'], 'unknown')
        self.assertIsNone(run.poll())

    def test_status_takes_no_slot_lock(self):
        # A reader that locked a free slot for a moment would make a run skip it.
        os.makedirs(self.dir)
        lock = os.path.join(self.dir, 'build.lock')
        with open(lock, 'w', encoding='utf-8'):
            pass
        with mock.patch.object(rs.fcntl, 'flock', side_effect=AssertionError('a reader took a lock')), \
                mock.patch.dict(os.environ, {'HOME': self.home}):
            self.assertEqual([slot['state'] for slot in rs.status(self.dir)['slots']], ['free', 'free'])
            self.assertFalse(rs.slot_locked(lock))

    def test_the_command_keeps_the_default_signals(self):
        # Python ignores SIGPIPE and SIGXFSZ. A command that inherits that does not end on a closed pipe.
        launcher = ['env', '--default-signal=PIPE,XFSZ', sys.executable, '-I', RUN_SLOT]
        result = subprocess.run([*launcher, 'grep', 'SigIgn', '/proc/self/status'], env=self.env,
                                capture_output=True, text=True, check=False, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        ignored = int(result.stdout.split()[1], 16)
        self.assertEqual(ignored & (1 << (signal.SIGPIPE - 1) | 1 << (signal.SIGXFSZ - 1)), 0, result.stdout)

    def test_a_plain_flock_holds_a_slot_with_no_record(self):
        os.makedirs(self.dir)
        fd = os.open(os.path.join(self.dir, 'build.lock'), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            slot = self.status()['slots'][0]
            self.assertEqual((slot['state'], slot['pid']), ('unknown', os.getpid()))
            self.assertIn('held with no record', self.tool('--status').stdout)
            self.assertEqual(self.tool('--free', '1').returncode, 1)
            # A run takes the other slot.
            run = self.start('sleep', '60')
            state = self.until(lambda s: len(self.held(s)) == 1, 'the run holds no slot')
            self.assertEqual(self.held(state)[0]['slot'], 2)
            self.assertEqual(self.held(state)[0]['pid'], run.pid)
        finally:
            os.close(fd)

    def test_a_lock_that_only_a_child_of_its_taker_holds_is_not_free(self):
        os.makedirs(self.dir)
        lock = os.path.join(self.dir, 'build.lock')
        # The taker locks the file, starts a child that keeps the descriptor, and ends.
        taker = ('import fcntl, os, subprocess, sys\n'
                 'fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o644)\n'
                 'fcntl.flock(fd, fcntl.LOCK_EX)\n'
                 'child = subprocess.Popen(["sleep", "60"], pass_fds=[fd], stdout=subprocess.DEVNULL,\n'
                 '                         stderr=subprocess.DEVNULL)\n'
                 'print(child.pid, flush=True)\n')
        result = subprocess.run([sys.executable, '-I', '-c', taker, lock], capture_output=True, text=True,
                                check=True, timeout=30)
        child = int(result.stdout)
        try:
            self.assertEqual(self.status()['slots'][0]['state'], 'unknown')
            self.assertEqual(self.tool('--free', '1').returncode, 1)
        finally:
            os.kill(child, signal.SIGTERM)
        self.until(lambda s: s['slots'][0]['state'] == 'free', 'the slot is not free after the child ended')

    def test_an_exclusive_run_holds_every_slot_and_free_refuses_it(self):
        run = self.start('--exclusive', 'sleep', '60', holder='measure')
        state = self.until(lambda s: len(self.held(s)) == 2, 'the exclusive run does not hold both slots')
        self.assertTrue(all(slot['exclusive'] and slot['pid'] == run.pid for slot in state['slots']))
        result = self.tool('--free', '1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('exclusive', result.stderr)
        self.assertIsNone(run.poll())

    def test_an_exclusive_run_waits_for_the_holders(self):
        one = self.start('sleep', '60')
        self.until(lambda s: len(self.held(s)) == 1, 'the run holds no slot')
        measure = self.start('--exclusive', 'sleep', '60')
        state = self.until(lambda s: len(s['waiters']) == 1, 'the exclusive run is no waiter')
        self.assertTrue(state['waiters'][0]['exclusive'])
        one.send_signal(signal.SIGTERM)
        state = self.until(lambda s: len(self.held(s)) == 2 and not s['waiters'],
                           'the exclusive run did not take the slots')
        self.assertEqual({slot['pid'] for slot in state['slots']}, {measure.pid})

    def test_an_exclusive_run_warns_about_a_gpu_whose_memory_is_full_at_the_start(self):
        self.gpu(1, used=15 * 2**30)
        self.gpu(2, used=13 * 2**30)
        # A connector is no card, whatever it holds. This one has a full memory of its own.
        self.gpu(9, used=15 * 2**30)
        os.rename(os.path.join(self.drm, 'card9'), os.path.join(self.drm, 'card1-DP-1'))
        result = self.tool('--exclusive', 'sleep', '0.5')
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)
        self.assertEqual(result.stderr, 'run-slot: warning: GPU 0000:01:00.0: its memory is 93% full '
                         f'(15.0 of 16.0 GiB). {rs.GPU_ADVICE}\n')

    def test_a_run_that_is_not_exclusive_does_not_look_at_the_gpus(self):
        self.gpu(1, used=15 * 2**30)
        result = self.tool('sleep', '0.2')
        self.assertEqual((result.returncode, result.stderr), (0, ''))

    def exclusive(self, *command):
        run = subprocess.Popen([sys.executable, '-I', RUN_SLOT, '--exclusive', *command], env=self.env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.procs.append(run)
        self.addCleanup(run.stderr.close)
        return run

    def test_an_exclusive_run_warns_when_the_memory_in_use_changes_much_while_it_runs(self):
        self.gpu(1, used=15 * 2**30)
        self.gpu(2, used=2**30)
        self.gpu(3, used=2**30)
        run = self.exclusive('sleep', '2')
        # The warning of card 1 is the end of the first look. So the later looks see what follows.
        self.assertIn('GPU 0000:01:00.0: its memory is 93% full', run.stderr.readline())
        self.gpu(1, used=3 * 2**30)  # A model goes.
        self.gpu(2, used=14 * 2**30)  # A model comes.
        self.gpu(3, used=3 * 2**30)  # The load of the command itself.
        self.assertRegex(run.stderr.readline(),
                         r'GPU 0000:01:00\.0: its memory in use changed from 15\.0 to 3\.0 GiB '
                         r'at \d\d:\d\d:\d\d\. ' + rs.GPU_ADVICE)
        self.assertIn('GPU 0000:02:00.0: its memory in use changed from 1.0 to 14.0 GiB', run.stderr.readline())
        # Memory that stays full gives no second warning.
        self.assertEqual(run.stderr.read(), '')
        self.assertEqual(run.wait(timeout=10), 0)

    def test_a_slow_load_gives_one_warning_for_each_step(self):
        total, base, lines = 16 * 2**30, {}, []
        for used in (1, 3, 5, 7, 8, 9, 10):
            lines += rs.gpu_warnings(base, {'gpu': (used * 2**30, total)})
        self.assertEqual(len(lines), 2, lines)
        self.assertIn('GPU gpu: its memory in use changed from 1.0 to 5.0 GiB', lines[0])
        self.assertIn('GPU gpu: its memory in use changed from 5.0 to 9.0 GiB', lines[1])
        self.assertEqual(base, {'gpu': 9 * 2**30})
        # A GPU that appears later gets a value to compare with, and no warning for a full memory.
        self.assertEqual(rs.gpu_warnings(base, {'new': (15 * 2**30, total)}), [])
        self.assertEqual(base['new'], 15 * 2**30)

    def test_a_period_that_is_no_number_stops_the_run(self):
        self.gpu(1, used=2**30)
        for value in ('often', 'inf', 'nan'):
            self.env['RUN_SLOT_GPU_PERIOD'] = value
            result = self.tool('--exclusive', 'true')
            self.assertEqual(result.returncode, 1, value)
            self.assertIn('RUN_SLOT_GPU_PERIOD is not a number', result.stderr)
        self.assertEqual(self.held(self.status()), [])

    def test_a_caller_that_ignores_sigchld_still_runs(self):
        self.gpu(1, used=15 * 2**30)
        ignore = ('import os, signal, sys; signal.signal(signal.SIGCHLD, signal.SIG_IGN); '
                  'os.execv(sys.argv[1], sys.argv[1:])')
        result = subprocess.run([sys.executable, '-I', '-c', ignore, sys.executable, '-I', RUN_SLOT,
                                 '--exclusive', 'sleep', '0.3'],
                                env=self.env, capture_output=True, text=True, check=False, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count('warning'), 1, result.stderr)

    def watchers(self):
        """The pids of the processes that run run-slot and are not in self.procs: the GPU watchers."""
        mine, found = {proc.pid for proc in self.procs}, []
        for pid in filter(str.isdigit, os.listdir('/proc')):
            try:
                with open(f'/proc/{pid}/cmdline', 'rb') as f:
                    words = f.read().split(b'\0')
                with open(f'/proc/{pid}/environ', 'rb') as f:
                    home = f'HOME={self.home}'.encode() in f.read().split(b'\0')
            except OSError:
                continue
            if home and RUN_SLOT.encode() in words and int(pid) not in mine:
                found.append(int(pid))
        return found

    def test_the_gpu_watcher_holds_no_lock_and_is_no_child_of_the_command(self):
        self.gpu(1, used=15 * 2**30)
        run = self.exclusive('sleep', '60')
        self.assertIn('93% full', run.stderr.readline())
        self.until(lambda s: len(self.held(s)) == 2, 'the exclusive run does not hold both slots')
        watchers = self.watchers()
        self.assertEqual(len(watchers), 1, watchers)
        with open(f'/proc/{watchers[0]}/stat', encoding='ascii') as f:
            parent = int(f.read().rsplit(')', 1)[1].split()[1])
        self.assertNotEqual(parent, run.pid)
        for name in ('build.lock', 'build.lock.2', 'build-gate.lock'):
            self.assertTrue(os.path.exists(os.path.join(self.dir, name)), name)
            self.assertFalse(rs.has_open(watchers[0], os.path.join(self.dir, name)), name)
        self.assertTrue(rs.has_open(run.pid, os.path.join(self.dir, 'build.lock')))
        run.send_signal(signal.SIGTERM)
        run.wait(timeout=10)
        end = time.monotonic() + 10
        while self.watchers() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(self.watchers(), [])

    def test_a_command_that_waits_for_all_its_children_ends(self):
        # A watcher that is a child of the command lives until the command ends. So this never ends.
        self.gpu(1, used=2**30)
        code = 'import os\ntry:\n    while True:\n        os.wait()\nexcept ChildProcessError:\n    pass\n'
        result = self.tool('--exclusive', sys.executable, '-I', '-c', code)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(self.held(self.status()), [])

    def test_a_run_goes_on_when_the_watcher_died(self):
        self.gpu(1, used=2**30)
        # The reader of the pipe is gone. The write gives EPIPE, and the run still reaches the exec.
        before = set(os.listdir('/proc/self/fd'))
        self.addCleanup(lambda: [os.close(int(fd)) for fd in set(os.listdir('/proc/self/fd')) - before
                                 if os.path.exists(f'/proc/self/fd/{fd}')])
        ready, go = os.pipe()
        os.close(ready)
        with mock.patch.dict(os.environ, self.env), mock.patch.object(rs, 'watch_gpus', return_value=go), \
                mock.patch.object(rs.signal, 'signal'), \
                mock.patch.object(rs.os, 'execvp', side_effect=OSError('reached the exec')):
            with self.assertRaises(SystemExit) as stop:
                rs.run(['true'], True)
        self.assertIn('reached the exec', str(stop.exception))

    def test_a_fork_that_fails_gives_no_watcher(self):
        self.gpu(1, used=2**30)
        before = set(os.listdir('/proc/self/fd'))
        with mock.patch.dict(os.environ, self.env), mock.patch.object(rs.os, 'fork', side_effect=OSError('no')):
            self.assertIsNone(rs.watch_gpus())
        self.assertEqual(set(os.listdir('/proc/self/fd')), before)

    def test_arguments(self):
        self.assertEqual(self.tool().returncode, 2)
        self.assertEqual(self.tool('--free').returncode, 2)
        self.assertEqual(self.tool('--free', '3').returncode, 2)
        self.assertEqual(self.tool('--free', 'x').returncode, 2)
        self.assertEqual(self.tool('--status', '--xml').returncode, 2)
        self.assertEqual(self.tool('--free', '2').returncode, 0)

    def test_status_reads_waiters_before_slots_so_a_transitioning_run_never_vanishes(self):
        os.makedirs(self.dir)
        pid, start = os.getpid(), rs.pid_start(os.getpid())
        wait_path = os.path.join(self.dir, f'wait.{pid}.json')
        slot_path = os.path.join(self.dir, 'slot.1.json')
        lock_path = os.path.join(self.dir, 'build.lock')
        wait_record = {'pid': pid, 'pid_start': start, 'command': ['make'], 'cwd': '/', 'since': 1.0,
                       'holder': 'gamma', 'exclusive': False}
        slot_record = dict(wait_record, unit=f'run-slot-1-{pid}-{start}.scope')

        # Simulate the waiter transitioning to a slot holder right between reading waiters and slots:
        # status() must report the run as held (and never missing from both lists or duplicated).
        real_waiters = rs.waiters
        lock_fd = None

        def waiters_then_take_slot(directory):
            nonlocal lock_fd
            found = real_waiters(directory)
            lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            rs.write_json(slot_path, slot_record)
            os.unlink(wait_path)
            return found

        wait_fd = os.open(wait_path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            fcntl.flock(wait_fd, fcntl.LOCK_EX)
            os.write(wait_fd, json.dumps(wait_record).encode())
            with mock.patch.object(rs, 'waiters', side_effect=waiters_then_take_slot), \
                    mock.patch.dict(os.environ, {'HOME': self.home, 'PHOSPHOR_BUILD_SLOTS': '2'}):
                state = rs.status(self.dir)
            self.assertEqual([slot['pid'] for slot in self.held(state)], [pid])
            self.assertEqual(state['waiters'], [])
        finally:
            os.close(wait_fd)
            if lock_fd is not None:
                os.close(lock_fd)

    def test_the_command_runs_and_gives_its_exit_status(self):
        self.assertEqual(self.tool('sh', '-c', 'exit 7').returncode, 7)
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])


@unittest.skipUnless(USER_SYSTEMD, 'needs systemd-run --user --scope')
class ScopeCases(Slots):
    fake_scope = False

    def in_scope(self, state):
        return len([slot for slot in self.held(state) if slot['idle_seconds'] is not None])

    def test_the_scope_has_the_name_of_the_record(self):
        run = self.start('sleep', '60')
        # The record is there before systemd-run makes the scope. Until then the slot has no idle time.
        state = self.until(lambda s: self.in_scope(s) == 1, 'the run is in no scope')
        slot = self.held(state)[0]
        self.assertEqual(slot['unit'], f"run-slot-1-{run.pid}-{slot['pid_start']}.scope")
        with open(f'/proc/{run.pid}/cgroup', encoding='utf-8') as f:
            self.assertTrue(f.read().strip().endswith('/' + slot['unit']))

    def test_idle_time_grows_while_the_cpu_time_stands(self):
        self.start('sleep', '60')
        self.until(lambda s: self.in_scope(s) == 1, 'the run is in no scope')
        # sleep can still use CPU time while it starts: wait for two equal samples.
        self.until(lambda s: (self.held(s)[0]['idle_seconds'] or 0) >= 2, 'the idle time does not grow')

    def test_idle_time_stays_zero_while_the_cpu_time_grows(self):
        self.start('sh', '-c', 'while :; do :; done')
        self.until(lambda s: self.in_scope(s) == 1, 'the run is in no scope')
        for _ in range(3):
            time.sleep(1.1)
            self.assertEqual(self.held(self.status())[0]['idle_seconds'], 0)

    def test_free_ends_one_run_only(self):
        one = self.start('sh', '-c', 'sleep 60 & sleep 60 & wait')
        self.until(lambda s: self.in_scope(s) == 1, 'the first run is in no scope')
        two = self.start('sleep', '60')
        self.until(lambda s: self.in_scope(s) == 2, 'the second run is in no scope')
        waiter = self.start('sleep', '60')
        self.until(lambda s: len(s['waiters']) == 1, 'the third run is no waiter')

        result = self.tool('--free', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('stopped run-slot-1-', result.stdout)
        one.wait(timeout=10)
        self.assertIsNone(two.poll())
        # The waiter takes the freed slot, and the other holder keeps its slot.
        state = self.until(lambda s: not s['waiters'], 'the waiter did not take the freed slot')
        self.assertEqual({slot['pid'] for slot in self.held(state)}, {two.pid, waiter.pid})

    def test_free_does_not_blame_the_run_that_takes_the_freed_slot(self):
        one = self.start('sleep', '60')
        self.until(lambda s: self.in_scope(s) == 1, 'the first run is in no scope')
        two = self.start('sleep', '60')
        state = self.until(lambda s: self.in_scope(s) == 2, 'the second run is in no scope')
        slot = next(entry['slot'] for entry in state['slots'] if entry['pid'] == one.pid)
        # An exclusive waiter blocks on the lock itself, and has the slot the moment it is free.
        measure = self.start('--exclusive', 'sleep', '60')
        self.until(lambda s: len(s['waiters']) == 1, 'the exclusive run is no waiter')
        if slot == 2:
            # It waits on slot 1 first: free that one, so it then blocks on slot 2.
            one, two = two, one
            slot = 1
        time.sleep(0.5)
        result = self.tool('--free', str(slot))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('left the scope', result.stderr)
        one.wait(timeout=10)
        self.assertIsNone(two.poll())
        self.assertIsNone(measure.poll())

    def test_free_names_a_process_that_left_the_scope(self):
        # The child moves to a scope of its own and keeps the slot descriptor.
        leak = 'systemd-run --user --scope --quiet --collect sleep 60 & sleep 60'
        run = self.start('sh', '-c', leak)
        state = self.until(lambda s: self.in_scope(s) == 1, 'the run is in no scope')
        unit, lock = state['slots'][0]['unit'], os.path.join(self.dir, 'build.lock')
        end = time.monotonic() + 30
        while not [pid for pid in rs.open_pids(lock) if rs.unit_of(pid) not in ('', unit)]:
            self.assertLess(time.monotonic(), end, 'the child did not leave the scope')
            time.sleep(0.1)
        result = self.tool('--free', '1')
        try:
            self.assertEqual(result.returncode, 1)
            self.assertIn('left the scope: pid ', result.stderr)
            run.wait(timeout=10)
        finally:
            for word in result.stderr.split('left the scope: pid ')[-1].split('.')[0].split(','):
                if word.strip().isdigit():
                    os.kill(int(word), signal.SIGTERM)
        self.until(lambda s: s['slots'][0]['state'] == 'free', 'the slot is not free after the last holder ended')


if __name__ == '__main__':
    unittest.main()
