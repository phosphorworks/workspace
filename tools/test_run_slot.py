# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests of tools/run-slot: the holder and waiter records, --status and --free, the run and its
exit status, the signals that run-slot passes on, the guard, and the stop of what stays in a scope.

  python3 -I tools/test_run_slot.py

The lock cases run everywhere: a fake systemd-run on PATH starts the command with no scope, and
a fake systemctl writes its arguments to a file. So a lock case never reaches the systemd of the
user. The scope cases need a user systemd (`systemd-run --user --scope`) and skip without one.
Every case uses a temporary HOME, so it never sees the slots of the machine.
"""

import faulthandler
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import pty
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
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


def is_session_leader(pid):
    try:
        return os.getsid(pid) == pid
    except OSError:
        return False


def wait_for_file(path, seconds=20):
    end = time.monotonic() + seconds
    while not os.path.exists(path):
        if time.monotonic() > end:
            raise AssertionError(f'{path} did not appear')
        time.sleep(0.05)


def read_words(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read().split()
    except FileNotFoundError:
        return []


def unit_of(pid):
    """The systemd unit of the cgroup of a pid: the last part of its cgroup path."""
    return rs.cgroup_of(pid).rsplit('/', 1)[-1]


def children_of(pid):
    """The pids of the children of a process."""
    found = []
    for task in os.listdir(f'/proc/{pid}/task'):
        try:
            with open(f'/proc/{pid}/task/{task}/children', encoding='ascii') as f:
                found += [int(word) for word in f.read().split()]
        except OSError:
            pass
    return found


def alive(pid):
    """Whether the pid runs and is no zombie."""
    try:
        with open(f'/proc/{pid}/stat', encoding='utf-8') as f:
            return f.read().rsplit(')', 1)[1].split()[0] != 'Z'
    except OSError:
        return False


# A command that starts a process which outlives it and keeps every descriptor of the command. The
# process writes its pid and the files that it has open to argv[1], then sleeps. The command
# waits for that file and ends with exit status argv[2]. With argv[3] "leave", the process moves
# to a scope of its own first, as a process that systemd-run starts does.
ORPHAN = r"""
import os, subprocess, sys, time
note, code, how = sys.argv[1], int(sys.argv[2]), sys.argv[3]
inner = ('import os, sys, time\n'
         'files = [os.path.realpath("/proc/self/fd/" + fd) for fd in os.listdir("/proc/self/fd")]\n'
         'with open(sys.argv[1] + ".tmp", "w") as f: f.write(" ".join([str(os.getpid())] + files))\n'
         'os.rename(sys.argv[1] + ".tmp", sys.argv[1])\n'
         'time.sleep(120)\n')
argv = [sys.executable, '-I', '-c', inner, note]
if how == 'leave':
    argv = ['systemd-run', '--user', '--scope', '--quiet', '--collect', *argv]
subprocess.Popen(argv, close_fds=False, start_new_session=True)
while not os.path.exists(note):
    time.sleep(0.05)
sys.exit(code)
"""


# A run-slot whose waiting is that of the version before the queue had an order. Its arguments are the
# path of run-slot and the arguments of the run.
OLDER = '''
import fcntl, importlib.machinery, importlib.util, os, sys, time
loader = importlib.machinery.SourceFileLoader('run_slot', sys.argv[1])
rs = importlib.util.module_from_spec(importlib.util.spec_from_loader('run_slot', loader))
loader.exec_module(rs)

def take(path, flags, waiter):
    fd = rs.take_lock(path, flags | fcntl.LOCK_NB)
    if fd is None:
        waiter.start()
        fd = rs.take_lock(path, flags)
    return fd

def wait_for_slots(directory, waiter):
    del waiter.record['slots']
    gate_path, held = os.path.join(directory, 'build-gate.lock'), []
    if waiter.record['exclusive']:
        gate = take(gate_path, fcntl.LOCK_EX, waiter)
        for slot in (1, 2):
            held.append((slot, take(rs.slot_file(directory, slot), fcntl.LOCK_EX, waiter)))
    else:
        gate = take(gate_path, fcntl.LOCK_SH, waiter)
        while not held:
            for slot in (1, 2):
                fd = rs.take_lock(rs.slot_file(directory, slot), fcntl.LOCK_EX | fcntl.LOCK_NB)
                if fd is not None:
                    held.append((slot, fd))
                    break
            if not held:
                waiter.start()
                time.sleep(2)
    os.close(gate)
    return held

rs.wait_for_slots = wait_for_slots
sys.exit(rs.main(sys.argv[2:]))
'''

# Seconds that one case may take. A case that hangs prints the stack of each thread and ends the suite.
CASE_LIMIT = 120


class Slots(unittest.TestCase):
    fake_scope = True

    def setUp(self):
        faulthandler.dump_traceback_later(CASE_LIMIT, exit=True)
        self.addCleanup(faulthandler.cancel_dump_traceback_later)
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
        # Nor does a case depend on the free memory of the machine.
        self.env['RUN_SLOT_MEMINFO'] = os.path.join(self.home, 'meminfo')
        self.memory(64)
        if self.fake_scope:
            fake = os.path.join(self.home, 'bin')
            os.makedirs(fake)
            path = os.path.join(fake, 'systemd-run')
            with open(path, 'w', encoding='utf-8') as f:
                # Everything after "--" is the command.
                f.write('#!/bin/sh\nwhile [ "$1" != -- ]; do shift; done\nshift\nexec "$@"\n')
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
            # It prints nothing, so "show" finds no unit.
            self.calls = os.path.join(self.home, 'systemctl-calls')
            path = os.path.join(fake, 'systemctl')
            with open(path, 'w', encoding='utf-8') as f:
                f.write(f'#!/bin/sh\necho "$*" >> {shlex.quote(self.calls)}\n')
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
                proc.send_signal(signal.SIGCONT)  # A case can leave a run stopped.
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

    def orphan(self, code, how):
        """Starts a run whose command leaves a process that outlives it. Returns the run, the pid
        of that process and the files that it had open."""
        note = os.path.join(self.home, f'orphan-{len(self.procs)}')
        run = self.start(sys.executable, '-I', '-c', ORPHAN, note, str(code), how)
        wait_for_file(note)
        with open(note, encoding='utf-8') as f:
            words = f.read().split(' ')
        pid = int(words[0])
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        return run, pid, words[1:]

    def memory(self, gib):
        """Writes the available memory that run-slot sees."""
        path = self.env['RUN_SLOT_MEMINFO']
        with open(path + '.new', 'w', encoding='ascii') as f:
            f.write(f'MemTotal:       99999999 kB\nMemAvailable:   {gib * 2**20} kB\n')
        os.replace(path + '.new', path)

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
                mock.patch.dict(os.environ, {'HOME': self.home, 'PHOSPHOR_BUILD_SLOTS': '2'}):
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
            result = self.tool('--free', '1')
            self.assertEqual(result.returncode, 1)
            self.assertIn(f'held by pid {os.getpid()}). Nothing stopped.', result.stderr)
            # A run takes the other slot.
            run = self.start('sleep', '60')
            state = self.until(lambda s: len(self.held(s)) == 1, 'the run holds no slot')
            self.assertEqual(self.held(state)[0]['slot'], 2)
            self.assertEqual(self.held(state)[0]['pid'], run.pid)
        finally:
            os.close(fd)

    def test_a_lock_holder_counts_where_proc_locks_leaves_out_its_line(self):
        # In a pid namespace, /proc/locks has no line for a taker that ended.
        os.makedirs(self.dir)
        lock = os.path.join(self.dir, 'build.lock')
        code = ('import fcntl, os, sys, time\n'
                'fcntl.flock(os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o644), fcntl.LOCK_EX)\n'
                'time.sleep(60)\n')
        holder = subprocess.Popen([sys.executable, '-I', '-c', code, lock])
        self.procs.append(holder)
        end = time.monotonic() + 10
        while not rs.slot_locked(lock):
            self.assertLess(time.monotonic(), end, 'the holder took no lock')
            time.sleep(0.05)
        with mock.patch.object(rs, 'flock_owners', return_value=[]), \
                mock.patch.object(rs, 'in_first_pid_namespace', return_value=False):
            self.assertTrue(rs.slot_locked(lock))
            self.assertEqual(rs.lock_holders(lock), [holder.pid])
        holder.send_signal(signal.SIGKILL)
        holder.wait(timeout=10)
        self.assertFalse(rs.slot_locked(lock))

    def test_a_holder_that_sees_the_lock_at_another_path_counts(self):
        # A sandbox can mount the home of the user at another path. Its descriptor then has that path.
        os.makedirs(self.dir)
        other = os.path.join(self.home, 'other')
        os.makedirs(other)
        lock = os.path.join(self.dir, 'build.lock')
        code = ('import fcntl, os, sys, time\n'
                'fcntl.flock(os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o644), fcntl.LOCK_EX)\n'
                'time.sleep(60)\n')
        if not shutil.which('unshare'):
            self.skipTest('no unshare')
        holder = subprocess.Popen(['unshare', '--user', '--map-root-user', '--mount', 'sh', '-c',
                                   'mount --bind "$1" "$2" && exec "$3" -I -c "$4" "$2/build.lock"', 'sh',
                                   self.dir, other, sys.executable, code], stderr=subprocess.DEVNULL)
        self.procs.append(holder)
        end = time.monotonic() + 10
        while not rs.flock_owners(lock):
            if holder.poll() is not None:
                self.skipTest('unshare cannot make a user and mount namespace here')
            self.assertLess(time.monotonic(), end, 'the holder took no lock')
            time.sleep(0.05)
        descriptors = rs.descriptors_on(holder.pid, lock)
        self.assertEqual(len(descriptors), 1)
        self.assertEqual(os.readlink(f'/proc/{holder.pid}/fd/{descriptors[0]}'), os.path.join(other, 'build.lock'))
        self.assertEqual(rs.lock_holders(lock), [holder.pid])
        with mock.patch.object(rs, 'flock_owners', return_value=[]), \
                mock.patch.object(rs, 'in_first_pid_namespace', return_value=False):
            self.assertTrue(rs.slot_locked(lock))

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
            # An older exclusive run blocks on the lock. It has the file open, but it holds no lock.
            waiter = self.older('--exclusive', 'sleep', '60')
            self.until(lambda s: len(s['waiters']) == 1, 'the exclusive run is no waiter')
            end = time.monotonic() + 10
            while waiter.pid not in rs.open_pids(lock):
                self.assertLess(time.monotonic(), end, 'the waiter did not open the lock file')
                time.sleep(0.05)
            slot = self.status()['slots'][0]
            self.assertEqual((slot['state'], slot['open_by']), ('unknown', [child]))
            self.assertEqual(self.tool('--free', '1').returncode, 1)
        finally:
            os.kill(child, signal.SIGTERM)
        self.until(lambda s: s['slots'][0].get('pid') == waiter.pid,
                   'the waiter did not take the slot that the child left')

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

    def wait_in_order(self, *commands):
        """Starts runs that wait, each one after the one before it is a waiter. Returns them."""
        runs = []
        for command in commands:
            runs.append(self.start(*command))
            self.until(lambda s: runs[-1].pid in self.waiting(s), 'the run is no waiter')
        return runs

    def waiting(self, state):
        return [waiter['pid'] for waiter in state['waiters']]

    def order(self):
        """The pids of the waiters in the order of their places."""
        return [waiter['pid'] for waiter in sorted(self.status()['waiters'], key=rs.place)]

    def holders(self, state):
        return {slot['pid'] for slot in self.held(state)}

    def fill(self):
        """Fills both slots. Returns the holders."""
        runs = [self.start('sleep', '60'), self.start('sleep', '60')]
        self.until(lambda s: len(self.held(s)) == 2, 'two runs hold no slots')
        return runs

    def older(self, *args):
        """Starts a run that waits as an older run-slot does: it writes no `slots`, it holds the gate
        while it waits, and it looks for a free slot with no order."""
        run = subprocess.Popen([sys.executable, '-I', '-c', OLDER, RUN_SLOT, *args], env=self.env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(run)
        return run

    def test_the_waiters_take_the_slots_in_their_order(self):
        holders = self.fill()
        waiting = self.wait_in_order(*[('sleep', '60')] * 4)
        order = [run.pid for run in waiting]
        self.assertEqual(self.waiting(self.status()), order)
        for index, ends in enumerate([*holders, *waiting[:2]]):
            ends.send_signal(signal.SIGTERM)
            state = self.until(lambda s: len(s['waiters']) == 3 - index and len(self.held(s)) == 2,
                               'no waiter took the slot')
            self.assertEqual(self.waiting(state), order[index + 1:])

    def test_a_new_run_does_not_pass_a_waiter(self):
        # The place counts, not the moment at which a run looks: the slot is free, and a waiter is first.
        os.makedirs(self.dir)
        with self.waiter_file(since=1.0, slots=2):
            run = self.start('sleep', '60')
            self.until(lambda s: run.pid in self.waiting(s), 'the run is no waiter')
            time.sleep(2.5)
            self.assertEqual(self.held(self.status()), [])
        self.until(lambda s: self.holders(s) == {run.pid}, 'the run did not take the slot')

    @contextmanager
    def waiter_file(self, **fields):
        """The locked file of a waiter that never takes a slot. Its pid is this test."""
        path = os.path.join(self.dir, f'wait.{os.getpid()}.json')
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.write(fd, json.dumps({'pid': os.getpid(), 'pid_start': rs.pid_start(os.getpid()), 'command': ['make'],
                                     'cwd': '/', 'holder': 'me', 'exclusive': False, **fields}).encode())
            yield
        finally:
            os.close(fd)
            os.unlink(path)

    def test_a_waiter_holds_up_only_the_slots_that_it_can_take(self):
        # An older run-slot has no field `slots` and knows two slots.
        os.makedirs(self.dir)
        self.env['PHOSPHOR_BUILD_SLOTS'] = '3'
        with self.waiter_file(since=time.time() - 60):
            run = self.start('sleep', '60')
            state = self.until(lambda s: self.holders(s) == {run.pid}, 'the run did not take slot 3')
            self.assertEqual([slot['slot'] for slot in self.held(state)], [3])
        run.send_signal(signal.SIGTERM)
        self.until(lambda s: not self.held(s), 'the run still has its slot')
        with self.waiter_file(since=1.0, slots=2, exclusive=True):
            late = self.start('sleep', '60')
            self.until(lambda s: late.pid in self.waiting(s), 'the run is no waiter')
            time.sleep(2.5)
            self.assertEqual(self.held(self.status()), [], 'the run passed an exclusive waiter')
        self.until(lambda s: self.holders(s) == {late.pid}, 'the run has no slot')

    def test_an_older_exclusive_waiter_does_not_hold_up_the_queue_for_ever(self):
        # A stopped older waiter can hold the gate, and the exclusive run then waits for ever.
        os.makedirs(self.dir)
        with self.waiter_file(since=time.time() - rs.EXCLUSIVE_WAIT - 1, exclusive=True):
            run = self.start('sleep', '60')
            self.until(lambda s: self.holders(s) == {run.pid}, 'the older waiter blocks the queue')

    def test_an_older_exclusive_run_that_collects_the_slots_does_not_hold_up_the_queue_for_ever(self):
        holders = self.fill()
        measure = self.older('--exclusive', 'sleep', '60')
        self.until(lambda s: measure.pid in self.waiting(s), 'the older exclusive run is no waiter')
        behind = self.older('sleep', '60')
        self.until(lambda s: behind.pid in self.waiting(s), 'the older run is no waiter')
        # The first one waits for slot 1 with the gate in its hand, and the second one waits for the gate.
        # Both wait longer than the limit, because the holder of slot 1 never ends.
        for waiter in (measure, behind):
            path = os.path.join(self.dir, f'wait.{waiter.pid}.json')
            record = {**rs.read_json(path), 'since': time.time() - rs.EXCLUSIVE_WAIT - 1}
            with open(path, 'r+', encoding='utf-8') as f:
                json.dump(record, f)
                f.truncate()
        in_slot = {slot['slot']: slot['pid'] for slot in self.status()['slots']}
        next(run for run in holders if run.pid == in_slot[2]).send_signal(signal.SIGTERM)
        run = self.start('sleep', '60')
        self.until(lambda s: self.holders(s) == {in_slot[1], run.pid}, 'the older exclusive run blocks slot 2')

    def test_no_run_with_more_slots_runs_beside_an_exclusive_run(self):
        for start, slots in ((self.start, '3'), (self.older, '3'), (self.start, '5')):
            with self.subTest(older=start == self.older, slots=slots):
                self.env['PHOSPHOR_BUILD_SLOTS'] = '2'
                measure = start('--exclusive', 'sleep', '60')
                self.until(lambda s: [slot['pid'] for slot in self.held(s)] == [measure.pid] * 2,
                           'the exclusive run has no slots')
                self.env['PHOSPHOR_BUILD_SLOTS'] = slots
                late, = self.wait_in_order(('sleep', '60'))
                time.sleep(1.5)
                self.assertEqual(self.waiting(self.status()), [late.pid])
                measure.send_signal(signal.SIGTERM)
                self.until(lambda s: self.holders(s) == {late.pid}, 'the run has no slot')
                late.send_signal(signal.SIGTERM)
                self.until(lambda s: not self.held(s), 'the run still has its slot')

    def test_a_stop_does_not_count_for_the_limit_of_an_exclusive_run(self):
        self.env['RUN_SLOT_EXCLUSIVE_WAIT'] = '12'
        self.fill()
        measure, second = self.wait_in_order(('--exclusive', 'sleep', '60'), ('sleep', '60'))
        measure.send_signal(signal.SIGSTOP)
        time.sleep(13)
        measure.send_signal(signal.SIGCONT)
        time.sleep(2)
        self.assertEqual(self.order(), [measure.pid, second.pid])

    def test_a_waiter_that_dies_loses_its_place(self):
        holders = self.fill()
        first, second = self.wait_in_order(('sleep', '60'), ('sleep', '60'))
        first.kill()
        first.wait()
        holders[0].send_signal(signal.SIGTERM)
        self.until(lambda s: second.pid in self.holders(s), 'the dead waiter blocks the queue')

    def test_a_stopped_waiter_does_not_hold_up_the_queue(self):
        holders = self.fill()
        first, second = self.wait_in_order(('--exclusive', 'sleep', '60'), ('sleep', '60'))
        first.send_signal(signal.SIGSTOP)
        holders[0].send_signal(signal.SIGTERM)
        self.until(lambda s: second.pid in self.holders(s), 'the stopped waiter blocks the queue')
        # It has the first place again when it continues.
        third, = self.wait_in_order(('sleep', '60'))
        first.send_signal(signal.SIGCONT)
        holders[1].send_signal(signal.SIGTERM)
        second.send_signal(signal.SIGTERM)
        state = self.until(lambda s: self.holders(s) == {first.pid}, 'the run that continued has no slot')
        self.assertEqual(self.waiting(state), [third.pid])

    def test_an_exclusive_run_has_its_place_in_the_queue(self):
        holders = self.fill()
        first, measure, last = self.wait_in_order(('sleep', '60'), ('--exclusive', 'sleep', '60'), ('sleep', '60'))
        holders[0].send_signal(signal.SIGTERM)
        self.until(lambda s: first.pid in self.holders(s), 'the first waiter has no slot')
        holders[1].send_signal(signal.SIGTERM)
        self.until(lambda s: len(self.held(s)) == 1, 'the second holder still has its slot')
        time.sleep(2.5)
        # The last run leaves the free slot to the exclusive run.
        self.assertEqual(self.waiting(self.status()), [measure.pid, last.pid])
        first.send_signal(signal.SIGTERM)
        self.until(lambda s: [slot['pid'] for slot in self.held(s)] == [measure.pid] * 2,
                   'the exclusive run has no slots')
        measure.send_signal(signal.SIGTERM)
        self.until(lambda s: self.holders(s) == {last.pid}, 'the last run has no slot')

    def test_an_exclusive_run_that_waits_too_long_goes_to_the_end(self):
        self.env['RUN_SLOT_EXCLUSIVE_WAIT'] = '3'
        holders = self.fill()
        measure, second = self.wait_in_order(('--exclusive', 'sleep', '60'), ('sleep', '60'))
        holders[0].send_signal(signal.SIGTERM)
        # The other holder never ends.
        state = self.until(lambda s: second.pid in self.holders(s), 'the exclusive run blocks the queue')
        self.assertEqual(self.waiting(state), [measure.pid])
        for run in (holders[1], second):
            run.send_signal(signal.SIGTERM)
        self.until(lambda s: self.holders(s) == {measure.pid}, 'the exclusive run has no slots')
        self.assertLess(state['waiters'][0]['since'], state['waiters'][0]['queued'])
        self.env['RUN_SLOT_EXCLUSIVE_WAIT'] = 'long'
        self.assertIn('RUN_SLOT_EXCLUSIVE_WAIT', self.tool('true').stderr)

    def test_a_plain_flock_of_slot_1_leaves_the_other_slot_to_the_queue(self):
        os.makedirs(self.dir)
        plain = subprocess.Popen(['flock', '--no-fork', os.path.join(self.dir, 'build.lock'), 'sleep', '60'])
        self.procs.append(plain)
        self.until(lambda s: s['slots'][0]['state'] == 'unknown', 'the flock does not hold slot 1')
        holder = self.start('sleep', '60')
        self.until(lambda s: self.holders(s) == {holder.pid}, 'the run holds no slot')
        first, second = self.wait_in_order(('sleep', '60'), ('sleep', '60'))
        holder.send_signal(signal.SIGTERM)
        state = self.until(lambda s: self.holders(s) == {first.pid}, 'the first waiter has no slot')
        self.assertEqual(self.waiting(state), [second.pid])
        plain.send_signal(signal.SIGTERM)
        self.until(lambda s: self.holders(s) == {first.pid, second.pid}, 'the second waiter has no slot')

    def test_older_waiters_and_new_ones_all_get_a_slot(self):
        holders = self.fill()
        runs = []
        for start, args in ((self.older, ['sleep', '1']), (self.start, ['sleep', '1']),
                            (self.older, ['--exclusive', 'sleep', '1']), (self.start, ['--exclusive', 'sleep', '1']),
                            (self.older, ['sleep', '1']), (self.start, ['sleep', '1'])):
            runs.append(start(*args))
            self.until(lambda s: runs[-1].pid in self.waiting(s), 'the run is no waiter')
        for run in holders:
            run.send_signal(signal.SIGTERM)
        for index, run in enumerate(runs):
            self.assertEqual(run.wait(timeout=60), 0, f'run {index}')
        self.assertEqual(self.waiting(self.status()), [])

    def test_a_new_run_waits_while_an_older_exclusive_run_collects_the_slots(self):
        holders = self.fill()
        measure = self.older('--exclusive', 'sleep', '60')
        self.until(lambda s: measure.pid in self.waiting(s), 'the older exclusive run is no waiter')
        late, = self.wait_in_order(('sleep', '60'))
        for run in holders:
            run.send_signal(signal.SIGTERM)
        state = self.until(lambda s: self.holders(s) == {measure.pid}, 'the older exclusive run has no slots')
        self.assertEqual(self.waiting(state), [late.pid])

    def age(self, run):
        """Makes the holder record of a run older than SETTLE."""
        def mine(state):
            return [slot for slot in self.held(state) if slot['pid'] == run.pid and slot['main_pid']]
        slot = mine(self.until(mine, 'the run holds no slot'))[0]['slot']
        path = os.path.join(self.dir, f'slot.{slot}.json')
        rs.write_json(path, {**rs.read_json(path), 'since': time.time() - rs.SETTLE - 1})

    def two_of_three(self):
        """Fills two of three slots with runs that are old enough. Returns them."""
        self.env['PHOSPHOR_BUILD_SLOTS'] = '3'
        runs = self.fill()
        for run in runs:
            self.age(run)
        return runs

    def test_the_default_is_three_slots_of_15_gib(self):
        with mock.patch.dict(os.environ):
            os.environ.pop('PHOSPHOR_BUILD_SLOTS', None)
            self.assertEqual(rs.slot_count(), 3)
        self.env.pop('PHOSPHOR_BUILD_MEMORY', None)
        argv, start = [], os.posix_spawnp

        def spawn(*args, **kwargs):
            argv.extend(args[1])
            return start(*args, **kwargs)

        with mock.patch.dict(os.environ):
            os.environ.pop('PHOSPHOR_BUILD_MEMORY', None)
            self.guarded_run(spawn)
        self.assertIn('MemoryMax=15G', argv)

    def test_a_third_run_starts_with_enough_memory(self):
        runs = self.two_of_three()
        third = self.start('sleep', '60')
        state = self.until(lambda s: len(self.held(s)) == 3, 'the third run has no slot')
        self.assertEqual(self.holders(state), {run.pid for run in (*runs, third)})
        self.assertIsNone(state['held_back'])

    def test_a_third_run_waits_for_memory(self):
        self.two_of_three()
        self.memory(14)
        third, = self.wait_in_order(('sleep', '60'))
        time.sleep(1.5)
        state = self.status()
        self.assertEqual(self.waiting(state), [third.pid])
        self.assertIn('14.0 GiB are available', state['held_back'])
        self.assertIn('no run starts now', self.tool('--status').stdout)
        self.memory(16)
        self.until(lambda s: third.pid in self.holders(s), 'the third run did not see the memory')

    def test_runs_that_start_together_count_each_other(self):
        self.env['PHOSPHOR_BUILD_SLOTS'] = '3'
        self.memory(1)
        for _ in range(5):
            runs = [self.start('sleep', '60') for _ in range(3)]
            state = self.until(lambda s: len(self.held(s)) + len(s['waiters']) == 3 and len(self.held(s)) >= 2,
                               'the runs did not start')
            time.sleep(1.2)
            state = self.status()
            self.assertEqual((len(self.held(state)), len(state['waiters'])), (2, 1))
            for run in runs:
                run.send_signal(signal.SIGTERM)
                run.wait(timeout=10)

    def test_a_run_that_has_its_lock_and_no_record_yet_is_new(self):
        old = self.start('sleep', '60')
        self.age(old)
        fd = os.open(os.path.join(self.dir, 'build.lock.2'), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with mock.patch.dict(os.environ, self.env):
                with self.waiter_file(since=time.time(), slots=3):
                    self.assertIn('seconds old', rs.why_no_further_run(self.dir, 3, mine=3))
                # A plain flock has no record and no waiter file. It does not hold the third run back for ever.
                self.assertIsNone(rs.why_no_further_run(self.dir, 3, mine=3))
        finally:
            os.close(fd)

    def test_a_run_counts_the_slots_that_it_does_not_use(self):
        one, two = self.two_of_three()
        third = self.start('sleep', '60')
        state = self.until(lambda s: len(self.held(s)) == 3, 'the third run has no slot')
        in_slot = {slot['slot']: slot['pid'] for slot in state['slots']}
        next(run for run in (one, two, third) if run.pid == in_slot[2]).send_signal(signal.SIGTERM)
        self.until(lambda s: len(self.held(s)) == 2, 'slot 2 is not free')
        self.memory(1)
        self.env['PHOSPHOR_BUILD_SLOTS'] = '2'
        late, = self.wait_in_order(('sleep', '60'))
        time.sleep(1.5)
        self.assertEqual(self.waiting(self.status()), [late.pid])

    def test_the_status_says_that_an_exclusive_run_waits_first(self):
        self.two_of_three()
        self.wait_in_order(('--exclusive', 'sleep', '60'), ('sleep', '60'))
        for gib in (1, 64):
            self.memory(gib)
            self.assertIn('is exclusive and waits', self.status()['held_back'])

    def test_low_memory_does_not_block_two_runs(self):
        self.memory(1)
        holders = self.two_of_three()
        first, second = self.wait_in_order(('sleep', '60'), ('sleep', '60'))
        holders[0].send_signal(signal.SIGTERM)
        state = self.until(lambda s: self.holders(s) == {holders[1].pid, first.pid}, 'the first waiter has no slot')
        self.assertEqual(self.waiting(state), [second.pid])

    def test_low_memory_does_not_block_an_exclusive_run(self):
        self.memory(1)
        holders = self.two_of_three()
        measure, last = self.wait_in_order(('--exclusive', 'sleep', '60'), ('sleep', '60'))
        for run in holders:
            run.send_signal(signal.SIGTERM)
        self.until(lambda s: [slot['pid'] for slot in self.held(s)] == [measure.pid] * 3,
                   'the exclusive run has no slots')
        measure.send_signal(signal.SIGTERM)
        self.until(lambda s: self.holders(s) == {last.pid}, 'the last run has no slot')

    def test_a_third_run_waits_until_the_newest_run_shows_its_memory(self):
        self.env['PHOSPHOR_BUILD_SLOTS'] = '3'
        one, two = self.fill()
        self.age(one)
        third, = self.wait_in_order(('sleep', '60'))
        self.assertIn('seconds old', self.status()['held_back'])
        self.age(two)
        self.until(lambda s: third.pid in self.holders(s), 'the third run has no slot')

    def test_no_run_starts_beside_an_older_exclusive_run(self):
        # The older run-slot takes slots 1 and 2 only, so slot 3 is free.
        self.env['PHOSPHOR_BUILD_SLOTS'] = '3'
        measure = self.older('--exclusive', 'sleep', '60')
        self.until(lambda s: self.holders(s) == {measure.pid}, 'the older exclusive run has no slots')
        late, = self.wait_in_order(('sleep', '60'))
        self.age(measure)
        time.sleep(1.5)
        state = self.status()
        self.assertEqual([slot['state'] for slot in state['slots']], ['held', 'held', 'free'])
        self.assertIn('exclusive', state['held_back'])
        measure.send_signal(signal.SIGTERM)
        self.until(lambda s: self.holders(s) == {late.pid}, 'the run has no slot')

    def test_an_unreadable_meminfo_does_not_hold_a_run_back(self):
        self.two_of_three()
        os.unlink(self.env['RUN_SLOT_MEMINFO'])
        third = self.start('sleep', '60')
        self.until(lambda s: third.pid in self.holders(s), 'the third run has no slot')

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

    def helpers(self):
        """The pids of the processes that run run-slot and are not in self.procs: the GPU watchers
        and the guards of the scopes."""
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

    def watchers(self):
        """The GPU watchers. A guard leads a session of its own, and a watcher does not."""
        return [pid for pid in self.helpers() if not is_session_leader(pid)]

    def guards(self):
        return [pid for pid in self.helpers() if is_session_leader(pid)]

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
        for name in ('build.lock', 'build.lock.2'):
            self.assertTrue(os.path.exists(os.path.join(self.dir, name)), name)
            self.assertFalse(rs.has_open(watchers[0], os.path.join(self.dir, name)), name)
        self.assertTrue(rs.has_open(run.pid, os.path.join(self.dir, 'build.lock')))
        run.send_signal(signal.SIGTERM)
        run.wait(timeout=10)
        end = time.monotonic() + 10
        while self.helpers() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(self.helpers(), [])

    def test_a_command_that_waits_for_all_its_children_ends(self):
        # A watcher that is a child of the command lives until the command ends. So this never ends.
        self.gpu(1, used=2**30)
        code = 'import os\ntry:\n    while True:\n        os.wait()\nexcept ChildProcessError:\n    pass\n'
        result = self.tool('--exclusive', sys.executable, '-I', '-c', code)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(self.held(self.status()), [])

    def test_a_run_goes_on_when_the_watcher_died(self):
        self.gpu(1, used=2**30)
        # The reader of the pipe is gone. The write gives EPIPE, and the run still reaches the start of systemd-run.
        before = set(os.listdir('/proc/self/fd'))
        self.addCleanup(lambda: [os.close(int(fd)) for fd in set(os.listdir('/proc/self/fd')) - before
                                 if os.path.exists(f'/proc/self/fd/{fd}')])
        ready, go = os.pipe()
        os.close(ready)
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        with mock.patch.dict(os.environ, self.env), mock.patch.object(rs, 'watch_gpus', return_value=go), \
                mock.patch.object(rs, 'guard_scope', return_value=None), mock.patch.object(rs.signal, 'signal'), \
                mock.patch.object(rs.os, 'posix_spawnp', side_effect=OSError('reached the start')):
            with self.assertRaises(SystemExit) as stop:
                rs.run(['true'], True)
        self.assertIn('reached the start', str(stop.exception))
        # The signals that run-slot waits for are not blocked after a start that failed.
        self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, []), mask)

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
        # run-slot waits for its guard, which holds copies of the locks. So both are gone now.
        self.assertEqual(self.guards(), [])
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])

    def test_a_process_that_outlives_the_command_holds_no_slot(self):
        # An ffmpeg that a test left behind once held slot 1 for minutes after its run ended.
        run, orphan, files = self.orphan(4, 'stay')
        self.assertEqual(run.wait(timeout=20), 4)
        lock = os.path.join(self.dir, 'build.lock')
        self.assertNotIn(lock, files)
        self.assertTrue(alive(orphan))
        self.assertFalse(rs.has_open(orphan, lock))
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])

    def test_the_record_names_the_main_process(self):
        run = self.start('sleep', '60')
        state = self.until(lambda s: self.held(s) and self.held(s)[0].get('main_pid'), 'the record has no main_pid')
        slot = self.held(state)[0]
        self.assertEqual(slot['pid'], run.pid)
        main = slot['main_pid']
        self.assertNotEqual(main, run.pid)
        with open(f'/proc/{main}/stat', encoding='ascii') as f:
            self.assertEqual(int(f.read().rsplit(')', 1)[1].split()[1]), run.pid)
        # run-slot holds the lock, and the command does not.
        lock = os.path.join(self.dir, 'build.lock')
        self.assertTrue(rs.has_open(run.pid, lock))
        self.assertFalse(rs.has_open(main, lock))

    def test_signals_that_run_slot_gets_reach_the_command(self):
        log = os.path.join(self.home, 'signals')
        code = ('import signal, sys\n'
                'def note(number, frame):\n'
                '    with open(sys.argv[1], "a") as f:\n'
                '        f.write(signal.Signals(number).name + "\\n")\n'
                '    if number == signal.SIGTERM:\n'
                '        sys.exit(5)\n'
                'for number in (signal.SIGINT, signal.SIGHUP, signal.SIGQUIT, signal.SIGTERM):\n'
                '    signal.signal(number, note)\n'
                'open(sys.argv[1] + ".ready", "w").close()\n'
                'while True:\n'
                '    signal.pause()\n')
        # run-slot leaves out each signal that its caller ignores, as under nohup. This one ignores none.
        run = subprocess.Popen(['env', '--default-signal=INT,HUP,QUIT,TERM', sys.executable, '-I', RUN_SLOT,
                                sys.executable, '-I', '-c', code, log], env=self.env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(run)
        wait_for_file(log + '.ready')
        names = []
        for number in (signal.SIGINT, signal.SIGHUP, signal.SIGQUIT):
            run.send_signal(number)
            names.append(number.name)
            end = time.monotonic() + 10
            while read_words(log) != names:
                self.assertLess(time.monotonic(), end, f'the command did not get {number.name}')
                time.sleep(0.05)
        run.send_signal(signal.SIGTERM)
        self.assertEqual(run.wait(timeout=10), 5)
        with open(log, encoding='utf-8') as f:
            self.assertEqual(f.read().split(), ['SIGINT', 'SIGHUP', 'SIGQUIT', 'SIGTERM'])
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])

    def test_run_slot_ends_by_the_signal_that_ended_the_command(self):
        run = self.start('sleep', '60')
        self.until(lambda s: self.held(s) and self.held(s)[0].get('main_pid'), 'the run did not start')
        run.send_signal(signal.SIGTERM)
        self.assertEqual(run.wait(timeout=10), -signal.SIGTERM)
        # A signal that dumps a core gives 128+N, so run-slot dumps no core of its own.
        self.assertEqual(rs.end_like(signal.SIGSEGV), 128 + signal.SIGSEGV)
        self.assertEqual(rs.end_like(7 << 8), 7)

    def in_terminal(self, number, log, act):
        """Runs run-slot as the session leader of a new terminal, with a command that counts the
        signal `number` and writes the count to `log`. `act` gets the terminal after the command is
        ready. Returns the exit status of run-slot and the count."""
        code = ('import signal, sys, time\n'
                'got = []\n'
                f'signal.signal({int(number)}, lambda *_: got.append(1))\n'
                'open(sys.argv[1] + ".ready", "w").close()\n'
                'end = time.monotonic() + 20\n'
                'while not got and time.monotonic() < end:\n'
                '    time.sleep(0.05)\n'
                'time.sleep(1)\n'
                'with open(sys.argv[1], "w") as f:\n'
                '    f.write(str(len(got)))\n')
        pid, master = pty.fork()
        if pid == 0:
            try:
                # A caller that ignores the signal would make run-slot leave it alone.
                signal.signal(number, signal.SIG_DFL)
                os.execve(sys.executable, [sys.executable, '-I', RUN_SLOT, sys.executable, '-I', '-c', code, log],
                          self.env)
            finally:
                os._exit(127)
        terminal = [master]

        def close():
            if terminal:
                os.close(terminal.pop())
        self.addCleanup(close)
        reaped = []

        def reap():
            if not reaped:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
        self.addCleanup(reap)
        wait_for_file(log + '.ready')
        act(master, close)
        wait_for_file(log)
        end = time.monotonic() + 20
        while not reaped:
            self.assertLess(time.monotonic(), end, 'run-slot did not end')
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                reaped.append(status)
            time.sleep(0.05)
        with open(log, encoding='utf-8') as f:
            return os.waitstatus_to_exitcode(reaped[0]), f.read()

    def test_a_signal_from_the_terminal_reaches_the_command_once(self):
        # The terminal sends ^C to the whole foreground process group, run-slot and the command.
        log = os.path.join(self.home, 'count')
        result = self.in_terminal(signal.SIGINT, log, lambda master, close: os.write(master, b'\x03'))
        self.assertEqual(result, (0, '1'))

    def test_a_hangup_of_the_terminal_reaches_the_command(self):
        # The kernel sends the hangup to the session leader, run-slot, and not to the command.
        log = os.path.join(self.home, 'count')
        result = self.in_terminal(signal.SIGHUP, log, lambda master, close: close())
        self.assertEqual(result, (0, '1'))

    def stops(self):
        """The stop calls of the fake systemctl."""
        try:
            with open(self.calls, encoding='utf-8') as f:
                return [line.split() for line in f if ' stop ' in f' {line}']
        except FileNotFoundError:
            return []

    def test_the_guard_stops_the_scope_when_run_slot_dies_first(self):
        run = self.start('sleep', '60')
        state = self.until(lambda s: self.held(s) and self.held(s)[0].get('main_pid'), 'the run did not start')
        unit, main = self.held(state)[0]['unit'], self.held(state)[0]['main_pid']
        self.addCleanup(lambda: alive(main) and os.kill(main, signal.SIGKILL))
        self.assertEqual(len(self.guards()), 1)
        guard = self.guards()[0]
        lock = os.path.join(self.dir, 'build.lock')
        # The guard has the copies of the locks once it read them.
        end = time.monotonic() + 10
        while not rs.has_open(guard, lock):
            self.assertLess(time.monotonic(), end, 'the guard holds no copy of the lock')
            time.sleep(0.05)
        run.send_signal(signal.SIGKILL)
        run.wait(timeout=10)
        # The fake scope never holds the command. So the guard waits for it, up to GUARD_WAIT
        # seconds, and keeps the slot held while it waits.
        slot = self.status()['slots'][0]
        # Outside the first pid namespace, /proc/locks leaves out the taker that ended.
        self.assertEqual((slot['state'], slot['open_by']), ('unknown', [guard]))
        self.assertIn(slot['pid'], (run.pid, None))
        self.assertIn(f'held by pid {guard}', self.tool('--status').stdout)
        self.assertEqual(self.stops(), [])
        os.kill(main, signal.SIGKILL)
        self.until(lambda s: not self.guards(), 'the guard did not end')
        self.assertEqual(self.stops(), [['--user', 'stop', unit]])
        self.assertEqual(self.status()['slots'][0]['state'], 'free')

    def fake_systemctl(self, show, stop):
        """Replaces the fake systemctl with one whose show and stop end with these exit statuses."""
        path = os.path.join(self.home, 'bin', 'systemctl')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(f'#!/bin/sh\necho "$*" >> {shlex.quote(self.calls)}\n'
                    f'case "$2" in show) exit {show};; stop) exit {stop};; esac\n')

    def test_a_run_that_cannot_read_its_scope_stops_it_anyway(self):
        self.fake_systemctl(show=1, stop=0)
        result = self.tool('true')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.until(lambda s: not self.guards(), 'the guard did not end')
        stops = self.stops()
        self.assertEqual(len(stops), 1, stops)
        self.assertRegex(' '.join(stops[0]), r'^--user stop run-slot-1-\d+-\d+\.scope$')

    def test_the_guard_stops_the_scope_again_when_the_stop_of_the_run_failed(self):
        self.fake_systemctl(show=1, stop=1)
        result = self.tool('true')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('The guard stops it again.', result.stderr)
        self.until(lambda s: not self.guards(), 'the guard did not end')
        stops = self.stops()
        self.assertEqual(len(stops), 2, stops)
        self.assertEqual(stops[0], stops[1])

    def test_the_guard_stops_nothing_after_a_run_that_ended(self):
        self.assertEqual(self.tool('true').returncode, 0)
        self.until(lambda s: not self.guards(), 'the guard did not end')
        self.assertEqual(self.stops(), [])
        # A run that ends while it waits for a slot gives its guard no unit.
        holders = [self.start('sleep', '60'), self.start('sleep', '60')]
        self.until(lambda s: len(self.held(s)) == 2, 'two runs hold no slots')
        waiter = self.start('sleep', '60')
        self.until(lambda s: len(s['waiters']) == 1, 'the third run is no waiter')
        waiter.send_signal(signal.SIGKILL)
        waiter.wait(timeout=10)
        self.until(lambda s: len(self.guards()) == 2, 'the guard of the waiter did not end')
        self.assertEqual(self.stops(), [])
        for run in holders:
            run.send_signal(signal.SIGTERM)

    def test_a_run_with_closed_standard_streams_works(self):
        # Else the socket of the guard could get the number of a standard stream, and the guard
        # would close it when it puts /dev/null on 0, 1 and 2.
        note = os.path.join(self.home, 'streams')
        code = ('import os, sys\n'
                'with open(sys.argv[1], "w") as f:\n'
                '    f.write(" ".join(os.path.realpath(f"/proc/self/fd/{fd}") for fd in (0, 1, 2)))\n')
        run = subprocess.Popen([sys.executable, '-I', RUN_SLOT, sys.executable, '-I', '-c', code, note],
                               env=self.env, preexec_fn=lambda: [os.close(fd) for fd in (0, 1, 2)])
        self.procs.append(run)
        self.assertEqual(run.wait(timeout=30), 0)
        with open(note, encoding='utf-8') as f:
            self.assertEqual(f.read(), ' '.join([os.devnull] * 3))
        self.assertEqual(self.guards(), [])
        self.assertEqual(self.stops(), [])
        # Python has no sys.stdout for a closed descriptor. run-slot still ends by the signal of the command.
        run = subprocess.Popen([sys.executable, '-I', RUN_SLOT, 'sleep', '60'], env=self.env,
                               preexec_fn=lambda: [os.close(fd) for fd in (0, 1, 2)])
        self.procs.append(run)
        self.until(lambda s: self.held(s) and self.held(s)[0].get('main_pid'), 'the run did not start')
        run.send_signal(signal.SIGTERM)
        self.assertEqual(run.wait(timeout=30), -signal.SIGTERM)

    def test_a_process_in_a_child_cgroup_of_the_scope_is_in_the_unit(self):
        unit = 'run-slot-1-2-3.scope'
        for group, inside in ((f'/app.slice/{unit}', True), (f'/app.slice/{unit}/moved', True),
                              (f'/app.slice/{unit}x', False), (f'/app.slice/{unit}x/moved', False), ('', False)):
            with mock.patch.object(rs, 'cgroup_of', return_value=group):
                self.assertEqual(rs.in_unit(1, unit), inside, group)
                self.assertEqual(rs.unit_group(1, unit), f'/app.slice/{unit}' if inside else '', group)

    def test_the_idle_time_counts_the_cpu_time_of_the_whole_scope(self):
        # The cpu.stat of the scope counts its child cgroups too.
        unit = 'run-slot-1-2-3.scope'
        record = {'pid': 2, 'unit': unit}
        os.makedirs(self.dir)
        with mock.patch.object(rs, 'main_process', return_value=1), \
                mock.patch.object(rs, 'cgroup_of', return_value=f'/app.slice/{unit}/moved'), \
                mock.patch.object(rs, 'cpu_usec', return_value=5) as cpu:
            self.assertEqual(rs.idle_seconds(self.dir, 1, record, time.time()), 0)
        cpu.assert_called_once_with(f'/app.slice/{unit}')

    def test_the_guard_does_not_wait_for_a_main_process_in_a_child_cgroup_or_a_zombie(self):
        unit = 'run-slot-1-1-1.scope'
        me = f'main {os.getpid()} {rs.pid_start(os.getpid())}'
        with mock.patch.object(rs, 'cgroup_of', return_value=f'/app.slice/{unit}/moved'), \
                mock.patch.object(rs, 'GUARD_WAIT', 2):
            self.assertEqual(self.guard_with(unit, 'spawn', me), [('stop', unit)])
        self.assertEqual(self.sleeps, 0)
        zombie = subprocess.Popen(['true'])
        self.addCleanup(zombie.wait)
        end = time.monotonic() + 10
        while rs.process_state(zombie.pid) != 'Z':
            self.assertLess(time.monotonic(), end, 'the child is no zombie')
            time.sleep(0.01)
        with mock.patch.object(rs, 'GUARD_WAIT', 2):
            main = f'main {zombie.pid} {rs.pid_start(zombie.pid)}'
            self.assertEqual(self.guard_with(unit, 'spawn', main), [('stop', unit)])
        self.assertEqual(self.sleeps, 0)

    def guarded_run(self, spawn=os.posix_spawnp):
        """Runs run-slot in this process with a guard of the test. Returns the result of run(), the
        steps in their order (the lines to the guard, the changes of the signal mask and the spawn)
        and the lines that the guard got."""
        mine, theirs = socket.socketpair()
        steps, lines = [], []

        def read():
            text = ''
            while 'done\n' not in text:
                data, fds, _, _ = socket.recv_fds(theirs, 4096, 253)
                for fd in fds:
                    os.close(fd)
                if not data:
                    break
                text += data.decode()
            lines.extend(text.split())
            theirs.close()  # finish_guard() waits for this EOF.

        reader = threading.Thread(target=read, daemon=True)
        # The thread blocks the signals that run-slot waits for. Else the kernel can give it the
        # SIGCHLD of the command, which it ignores, and run() waits forever.
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCHLD, *rs.FORWARDED})
        reader.start()
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        before = set(os.listdir('/proc/self/fd'))
        self.addCleanup(lambda: [os.close(int(fd)) for fd in set(os.listdir('/proc/self/fd')) - before
                                 if os.path.exists(f'/proc/self/fd/{fd}')])
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, mask)
        tell, set_mask = rs.tell_guard, signal.pthread_sigmask

        def told(channel, text, fds=()):
            steps.append(text.split()[0] if text.startswith('main ') else text)
            return tell(channel, text, fds)

        def masked(how, numbers):
            steps.append('block' if how == signal.SIG_BLOCK else 'restore')
            return set_mask(how, numbers)

        def spawned(*args, **kwargs):
            steps.append('posix_spawnp')
            child = spawn(*args, **kwargs)
            time.sleep(0.2)  # The command ends before run() waits for it, as on a slow machine.
            return child

        with mock.patch.dict(os.environ, self.env), mock.patch.object(rs, 'guard_scope', return_value=mine), \
                mock.patch.object(rs, 'tell_guard', side_effect=told), \
                mock.patch.object(rs.signal, 'pthread_sigmask', side_effect=masked), \
                mock.patch.object(rs.os, 'posix_spawnp', side_effect=spawned):
            try:
                result = rs.run(['true'], False)
            except SystemExit as end:
                result = end
        reader.join(timeout=10)
        return result, steps, lines

    def test_the_guard_gets_each_line_before_the_step_that_it_guards(self):
        result, steps, lines = self.guarded_run()
        self.assertEqual(result, 0)
        unit = lines[0]
        # The mask comes back before the leftovers stop, so a ^C there ends run-slot.
        self.assertEqual(steps, [unit, 'block', 'spawn', 'posix_spawnp', 'main', 'restore', 'done'])
        self.assertEqual(lines[1:3] + lines[5:], ['spawn', 'main', 'done'])
        self.assertTrue(lines[3].isdigit() and lines[4].isdigit(), lines)
        # A spawn that fails tells the guard "done" before a pending signal can end run-slot.
        result, steps, lines = self.guarded_run(spawn=mock.Mock(side_effect=OSError('no such file')))
        self.assertIsInstance(result, SystemExit)
        self.assertEqual(steps, [lines[0], 'block', 'spawn', 'posix_spawnp', 'done', 'restore'])
        self.assertEqual(lines[1:], ['spawn', 'done'])

    def guard_with(self, *lines, states=None):
        """Runs the work of the guard in this process on the lines given, with a fake systemctl.
        `states` are the answers of unit_state, which the guard takes from the list. Returns the
        units that it stopped."""
        mine, theirs = socket.socketpair()
        for line in lines:
            mine.sendall(f'{line}\n'.encode())
        mine.close()
        stopped, answers = [], states if states is not None else []
        # An answer that the list does not have fails the test with an IndexError.
        with mock.patch.object(rs, 'systemctl', side_effect=lambda *args, **_: stopped.append(args) or 0), \
                mock.patch.object(rs, 'unit_state', side_effect=lambda unit: answers.pop(0)), \
                mock.patch.object(rs.time, 'sleep') as sleep:
            rs.guard(theirs)
        theirs.close()
        self.sleeps = sleep.call_count
        return stopped

    def test_the_guard_stops_only_a_run_that_started_and_did_not_end(self):
        unit = 'run-slot-1-1-1.scope'
        self.assertEqual(self.guard_with(), [])
        self.assertEqual(self.guard_with(unit), [])  # run-slot died before it started systemd-run.
        self.assertEqual(self.guard_with(unit, 'spawn', 'main 1 1', 'done'), [])
        self.assertEqual(self.guard_with('other.scope', 'spawn'), [])

    def test_the_guard_waits_as_long_for_a_unit_as_for_a_main_process(self):
        unit = 'run-slot-1-1-1.scope'
        with mock.patch.object(rs, 'GUARD_WAIT', 0):
            self.assertEqual(self.guard_with(unit, 'spawn', states=[]), [('stop', unit)])

    def test_the_guard_kills_a_systemd_run_that_does_not_reach_the_scope(self):
        unit = 'run-slot-1-1-1.scope'
        # A process that gives itself the name of systemd-run. A copy of sleep does not work with a
        # coreutils that picks the program from its own name.
        code = ('import time\n'
                'with open("/proc/self/comm", "w") as f:\n'
                '    f.write("systemd-run")\n'
                'time.sleep(60)\n')
        stuck = subprocess.Popen([sys.executable, '-I', '-c', code])
        other = subprocess.Popen(['sleep', '60'])  # A command that left the scope.
        self.procs += [stuck, other]
        for proc, name in ((stuck, 'systemd-run'), (other, 'sleep')):
            end = time.monotonic() + 10
            while rs.command_name(proc.pid) != name:
                self.assertLess(time.monotonic(), end, f'{name} did not start')
                time.sleep(0.01)
        with mock.patch.object(rs, 'GUARD_WAIT', 0):
            for proc in (stuck, other):
                main = f'main {proc.pid} {rs.pid_start(proc.pid)}'
                self.assertEqual(self.guard_with(unit, 'spawn', main), [('stop', unit)])
        self.assertEqual(stuck.wait(timeout=10), -signal.SIGKILL)
        with self.assertRaises(subprocess.TimeoutExpired):
            other.wait(timeout=0.5)

    def test_the_lock_copies_of_the_guard_close_at_an_exec(self):
        unit = 'run-slot-1-1-1.scope'
        path = os.path.join(self.home, 'lock')
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        self.addCleanup(os.close, fd)
        mine, theirs = socket.socketpair()
        socket.send_fds(mine, [f'{unit}\nspawn\n'.encode()], [fd])
        mine.close()
        copies = []

        def look(*args, **kwargs):
            for name in os.listdir('/proc/self/fd'):
                try:
                    if int(name) != fd and os.readlink(f'/proc/self/fd/{name}') == path:
                        copies.append(os.get_inheritable(int(name)))
                        # The guard closes its copies when it ends. This one runs in the test.
                        self.addCleanup(os.close, int(name))
                except OSError:
                    pass
            return 0

        with mock.patch.object(rs, 'systemctl', side_effect=look), \
                mock.patch.object(rs, 'unit_state', return_value='active'):
            rs.guard(theirs)
        theirs.close()
        self.assertEqual(copies, [False])

    def test_the_run_confirms_that_the_scope_stopped(self):
        unit = 'run-slot-1-1-1.scope'
        show = subprocess.CompletedProcess([], 0, stdout=f'/app.slice/{unit}\n')
        # The exit status of the stop, whether the scope has a process before and after it, and the result.
        for stop, before, after, empty in ((0, True, True, False), (0, True, False, True), (5, True, False, True),
                                           (1, True, False, False), (0, False, None, True)):
            err = io.StringIO()
            with mock.patch.object(rs.subprocess, 'run', return_value=show), \
                    mock.patch.object(rs, 'systemctl', return_value=stop) as systemctl, \
                    mock.patch.object(rs, 'scope_populated', side_effect=[before, after]), \
                    mock.patch.object(rs.os, 'walk', return_value=[]), redirect_stderr(err):
                self.assertEqual(rs.stop_leftovers(unit), empty, (stop, before, after))
            self.assertEqual(systemctl.call_count, 1 if before else 0)
            self.assertEqual('cannot confirm' in err.getvalue(), not empty, err.getvalue())
        # Without a guard, the message names the stop that the user must do.
        err = io.StringIO()
        with mock.patch.object(rs.subprocess, 'run', return_value=show), \
                mock.patch.object(rs, 'systemctl', return_value=1), \
                mock.patch.object(rs, 'scope_populated', side_effect=[True, None]), \
                mock.patch.object(rs.os, 'walk', return_value=[]), redirect_stderr(err):
            self.assertFalse(rs.stop_leftovers(unit, guarded=False))
        self.assertIn(f'cannot confirm that {unit} has stopped. Stop it with `systemctl --user stop {unit}`.',
                      err.getvalue())
        # systemd removes the cgroup of a scope that stopped. Before the stop, a cgroup that run-slot
        # cannot find shows nothing, as in a sandbox with no /sys/fs/cgroup.
        missing = '/run-slot-test-no-such-group'
        self.assertIsNone(rs.scope_populated(missing))
        self.assertIs(rs.scope_populated(missing, gone=False), False)
        missing_show = subprocess.CompletedProcess([], 0, stdout=f'{missing}\n')
        with mock.patch.object(rs.subprocess, 'run', return_value=missing_show), \
                mock.patch.object(rs, 'systemctl', return_value=0) as systemctl, redirect_stderr(io.StringIO()):
            self.assertTrue(rs.stop_leftovers(unit))
        systemctl.assert_called_once_with('stop', unit, quiet=True, timeout=None)

    def test_free_reads_a_record_again_until_it_names_the_main_process(self):
        run = self.start('sleep', '60')
        state = self.until(lambda s: self.held(s) and self.held(s)[0].get('main_pid'), 'the run did not start')
        main = self.held(state)[0]['main_pid']
        self.addCleanup(lambda: alive(main) and os.kill(main, signal.SIGKILL))
        read, looked = rs.holder_record, []
        first = []

        def record(directory, slot):
            found = read(directory, slot)
            if not first:
                # The record as run-slot writes it before the start of the command.
                first.append(found)
                return dict(found, main_pid=None, main_pid_start=None)
            return found

        def stop(*args, **kwargs):
            os.kill(main, signal.SIGTERM)
            return 0

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(rs, 'holder_record', side_effect=record), \
                mock.patch.object(rs, 'in_unit', side_effect=lambda pid, unit: looked.append(pid) or True), \
                mock.patch.object(rs, 'unit_state', side_effect=lambda unit: 'active' if looked else 'inactive'), \
                mock.patch.object(rs, 'systemctl', side_effect=stop), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(rs.free(self.dir, 1), 0, err.getvalue())
        self.assertEqual(looked, [main])
        self.assertEqual(run.wait(timeout=10), -signal.SIGTERM)

    def test_free_in_a_pid_namespace_names_a_guard_that_still_holds_the_slot(self):
        # There, /proc/locks leaves out run-slot when it has ended, but its guard still stops the scope.
        run = self.start('sleep', '60')
        state = self.until(lambda s: self.held(s) and self.held(s)[0].get('main_pid'), 'the run did not start')
        main = self.held(state)[0]['main_pid']
        self.addCleanup(lambda: alive(main) and os.kill(main, signal.SIGKILL))
        lock = os.path.join(self.dir, 'build.lock')
        end = time.monotonic() + 10
        while len(self.guards()) != 1 or not rs.has_open(self.guards()[0], lock):
            self.assertLess(time.monotonic(), end, 'the guard holds no copy of the lock')
            time.sleep(0.05)
        guard = self.guards()[0]
        owners = rs.flock_owners

        def stop(*args, **kwargs):
            # run-slot ends, and the guard waits for the scope, as after a stop that systemctl did not confirm.
            run.send_signal(signal.SIGKILL)
            run.wait(timeout=10)
            return 0

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(rs, 'in_first_pid_namespace', return_value=False), \
                mock.patch.object(rs, 'flock_owners', side_effect=lambda path: [p for p in owners(path) if alive(p)]), \
                mock.patch.object(rs, 'in_unit', return_value=True), \
                mock.patch.object(rs, 'unit_state', return_value='active'), \
                mock.patch.object(rs, 'systemctl', side_effect=stop), \
                mock.patch.object(rs, 'FREE_WAIT', 0), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(rs.free(self.dir, 1), 1)
        self.assertIn(f'still held after the stop, by pid {guard}.', err.getvalue())
        os.kill(main, signal.SIGKILL)
        self.until(lambda s: not self.guards(), 'the guard did not end')

    def test_children_of_a_process_with_another_start_time_get_no_sigcont(self):
        child = subprocess.Popen(['sleep', '60'])
        self.procs.append(child)
        os.kill(child.pid, signal.SIGSTOP)
        self.addCleanup(lambda: child.poll() is None and os.kill(child.pid, signal.SIGCONT))
        end = time.monotonic() + 10
        while rs.process_state(child.pid) != 'T':
            self.assertLess(time.monotonic(), end, 'the child did not stop')
            time.sleep(0.01)
        rs.continue_children(os.getpid(), rs.pid_start(os.getpid()) + 1)
        time.sleep(0.2)
        self.assertEqual(rs.process_state(child.pid), 'T')
        rs.continue_children(os.getpid(), rs.pid_start(os.getpid()))
        end = time.monotonic() + 10
        while rs.process_state(child.pid) == 'T':
            self.assertLess(time.monotonic(), end, 'the child did not continue')
            time.sleep(0.01)

    def test_free_lets_run_slot_finish_a_run_whose_command_ended(self):
        # The command ended and its scope is gone, but run-slot is still at work (it stops leftovers).
        run = self.start('sleep', '60')
        state = self.until(lambda s: self.held(s) and self.held(s)[0].get('main_pid'), 'the run did not start')
        main = self.held(state)[0]['main_pid']
        self.addCleanup(lambda: alive(main) and os.kill(main, signal.SIGKILL))

        def running(pid):
            # The command ends now. run-slot is not stopped.
            os.kill(main, signal.SIGTERM)
            return 'S'

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(rs, 'main_process', return_value=None), \
                mock.patch.object(rs, 'unit_state', return_value='inactive'), \
                mock.patch.object(rs, 'process_state', side_effect=running), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(rs.free(self.dir, 1), 0)
        self.assertIn(f'has ended, and run-slot (pid {run.pid}) finishes it.', out.getvalue())
        self.assertEqual(err.getvalue(), '')
        self.assertEqual(run.wait(timeout=10), -signal.SIGTERM)

    def test_the_guard_waits_for_a_scope_that_systemd_run_still_makes(self):
        # run-slot died after it started systemd-run, before it named the main process.
        unit = 'run-slot-1-1-1.scope'
        states = ['inactive', 'activating', 'active']
        self.assertEqual(self.guard_with(unit, 'spawn', states=states), [('stop', unit)])
        self.assertEqual(states, [])
        # A scope that started and ended between two looks ends the wait too.
        states = ['activating', 'inactive']
        self.assertEqual(self.guard_with(unit, 'spawn', states=states), [('stop', unit)])
        self.assertEqual(states, [])

    def test_a_signal_that_the_command_may_not_get_does_not_end_run_slot(self):
        # The command changed its user (sudo), so run-slot may not signal it.
        info = mock.Mock(si_code=0, si_signo=signal.SIGTERM)
        with mock.patch.object(rs.os, 'kill', side_effect=PermissionError('not permitted')):
            rs.forward(os.getpid(), info)

    def test_a_signal_before_the_start_ends_the_run_without_a_command(self):
        # A ^C that comes after run-slot blocked the signals and before the command started.
        before = set(os.listdir('/proc/self/fd'))
        self.addCleanup(lambda: [os.close(int(fd)) for fd in set(os.listdir('/proc/self/fd')) - before
                                 if os.path.exists(f'/proc/self/fd/{fd}')])
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, mask)
        with mock.patch.dict(os.environ, self.env), mock.patch.object(rs, 'guard_scope', return_value=None), \
                mock.patch.object(rs.signal, 'signal'), \
                mock.patch.object(rs.signal, 'sigpending', return_value={signal.SIGINT}), \
                mock.patch.object(rs, 'end_like', side_effect=lambda status: f'ended by {status}'), \
                mock.patch.object(rs.os, 'posix_spawnp', side_effect=AssertionError('the command started')):
            self.assertEqual(rs.run(['true'], False), f'ended by {signal.SIGINT}')
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])

    def test_a_waiter_that_gets_sigint_ends_by_it(self):
        # A shell loop around run-slot stops only when run-slot ends by SIGINT.
        holders = [self.start('sleep', '60'), self.start('sleep', '60')]
        self.until(lambda s: len(self.held(s)) == 2, 'two runs hold no slots')
        waiter = subprocess.Popen(['env', '--default-signal=INT', sys.executable, '-I', RUN_SLOT, 'sleep', '60'],
                                  env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.procs.append(waiter)
        self.addCleanup(waiter.stderr.close)
        self.until(lambda s: len(s['waiters']) == 1, 'the third run is no waiter')
        waiter.send_signal(signal.SIGINT)
        self.assertEqual(waiter.wait(timeout=10), -signal.SIGINT)
        # Python alone also ends by SIGINT, but it prints a traceback first.
        self.assertEqual(waiter.stderr.read(), '')
        for run in holders:
            run.send_signal(signal.SIGTERM)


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
        with open(f"/proc/{slot['main_pid']}/cgroup", encoding='utf-8') as f:
            self.assertTrue(f.read().strip().endswith('/' + slot['unit']))
        # run-slot itself stays out of the scope.
        self.assertFalse(rs.in_unit(run.pid, slot['unit']))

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
        self.assertEqual(one.wait(timeout=10), -signal.SIGTERM)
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
        self.assertNotIn('still held after the stop', result.stderr)
        one.wait(timeout=10)
        self.assertIsNone(two.poll())
        self.assertIsNone(measure.poll())

    def unit_ended(self, unit):
        """Whether the unit is inactive or gone. is-active is false already while a unit stops."""
        state = subprocess.run(['systemctl', '--user', 'show', '--property=ActiveState', '--value', unit],
                               capture_output=True, text=True, check=False, timeout=60).stdout.strip()
        return state in ('inactive', 'failed', '')

    def test_the_run_stops_what_stays_in_the_scope_after_the_command(self):
        run, orphan, files = self.orphan(4, 'stay')
        self.assertNotIn(os.path.join(self.dir, 'build.lock'), files)
        unit = unit_of(orphan)
        self.assertTrue(unit.startswith(f'run-slot-1-{run.pid}-'), unit)
        self.assertEqual(run.wait(timeout=30), 4)
        # The stop waits for the scope, so the process is gone and the slot is free when run-slot ends.
        self.assertFalse(alive(orphan))
        self.assertTrue(self.unit_ended(unit))
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])

    def test_the_run_says_what_it_stopped(self):
        note = os.path.join(self.home, 'note')
        result = self.tool(sys.executable, '-I', '-c', ORPHAN, note, '0', 'stay')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stderr, r'run-slot: the command ended, and 1 of its processes stayed in '
                                        r'run-slot-1-\d+-\d+\.scope \(pid \d+\)\. Stopping them\.')
        self.assertNotIn('cannot confirm', result.stderr)

    def test_the_run_stops_a_process_that_moved_to_a_child_cgroup_of_the_scope(self):
        # The cgroup.procs file of the scope does not list that process.
        note = os.path.join(self.home, 'note')
        code = ('import os, subprocess, sys\n'
                'with open("/proc/self/cgroup") as f:\n'
                '    group = "/sys/fs/cgroup" + f.read().strip().split(":", 2)[2]\n'
                'child = subprocess.Popen(["sleep", "120"], start_new_session=True)\n'
                'os.mkdir(group + "/moved")\n'
                'with open(group + "/moved/cgroup.procs", "w") as f:\n'
                '    f.write(str(child.pid))\n'
                'with open(sys.argv[1], "w") as f:\n'
                '    f.write(f"{child.pid} {group}/moved")\n')
        result = self.tool(sys.executable, '-I', '-c', code, note)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(note, encoding='utf-8') as f:
            child, moved = f.read().split(' ', 1)
        child = int(child)
        self.addCleanup(lambda: alive(child) and os.kill(child, signal.SIGKILL))
        self.assertIn('1 of its processes stayed in run-slot-1-', result.stderr)
        self.assertIn(f'(pid {child}). Stopping them.', result.stderr)
        self.assertNotIn('cannot confirm', result.stderr)
        self.assertFalse(alive(child))
        # systemd removes the child cgroup with the scope.
        self.assertFalse(os.path.exists(moved), moved)
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])

    def test_a_process_that_left_the_scope_holds_no_slot(self):
        # As in that incident, a process of the command outlives the run, here in a scope of its own.
        run, orphan, files = self.orphan(3, 'leave')
        self.assertNotIn(os.path.join(self.dir, 'build.lock'), files)
        self.assertEqual(run.wait(timeout=30), 3)
        self.assertTrue(alive(orphan))
        self.assertFalse(rs.has_open(orphan, os.path.join(self.dir, 'build.lock')))
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])

    def test_a_scope_whose_run_slot_died_stops_and_keeps_the_slot_until_then(self):
        # The child of the command is in a session of its own, and it ends 2 seconds after SIGTERM.
        # Only the stop of the scope ends it.
        note = os.path.join(self.home, 'trap-is-set')
        code = ('import subprocess, sys, time\n'
                'subprocess.Popen(["sh", "-c", "trap \'sleep 2; exit 0\' TERM; echo set > \\"$0\\"; "\n'
                '                  "while :; do sleep 0.1; done", sys.argv[1]], start_new_session=True)\n'
                'time.sleep(120)\n')
        run = self.start(sys.executable, '-I', '-c', code, note)
        wait_for_file(note)
        state = self.until(lambda s: self.in_scope(s) == 1, 'the run is in no scope')
        unit, main = self.held(state)[0]['unit'], self.held(state)[0]['main_pid']
        run.send_signal(signal.SIGKILL)
        run.wait(timeout=10)
        # The guard keeps the slot while the scope stops.
        self.assertNotEqual(self.status()['slots'][0]['state'], 'free')
        end = time.monotonic() + 60
        while not self.unit_ended(unit) and time.monotonic() < end:
            time.sleep(0.2)
        self.assertTrue(self.unit_ended(unit))
        self.assertFalse(alive(main))
        self.until(lambda s: [slot['state'] for slot in s['slots']] == ['free', 'free'], 'the slot is not free')

    def test_free_continues_a_stopped_run_slot_whose_scope_ended(self):
        # The scope ended without run-slot, for example at the memory cap, while ^Z stopped run-slot.
        run = self.start('sleep', '60')
        state = self.until(lambda s: self.in_scope(s) == 1, 'the run is in no scope')
        unit = self.held(state)[0]['unit']
        run.send_signal(signal.SIGSTOP)
        subprocess.run(['systemctl', '--user', 'stop', unit], check=True, timeout=60)
        result = self.tool('--free', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--free continues run-slot', result.stdout)
        self.assertEqual(run.wait(timeout=10), -signal.SIGTERM)

    def test_free_waits_for_a_run_that_stops_its_leftovers(self):
        # The command ends, and its child takes 3 seconds to end after SIGTERM.
        code = ('import subprocess, sys, time\n'
                'subprocess.Popen(["sh", "-c", "trap \'sleep 3; exit 0\' TERM; while :; do sleep 0.1; done"],\n'
                '                 start_new_session=True)\n'
                'time.sleep(1)\n')
        run = self.start(sys.executable, '-I', '-c', code)
        state = self.until(lambda s: self.in_scope(s) == 1, 'the run is in no scope')
        main = self.held(state)[0]['main_pid']
        end = time.monotonic() + 20
        while alive(main):
            self.assertLess(time.monotonic(), end, 'the command did not end')
            time.sleep(0.05)
        result = self.tool('--free', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(run.wait(timeout=30), 0)
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])

    def test_free_stops_a_scope_that_already_stops_and_waits_for_it(self):
        # The command ends 3 seconds after SIGTERM, so the scope stays in "deactivating" that long.
        run = self.start('sh', '-c', "trap 'sleep 3; exit 0' TERM; while :; do sleep 0.1; done")
        state = self.until(lambda s: self.in_scope(s) == 1, 'the run is in no scope')
        unit, main = self.held(state)[0]['unit'], self.held(state)[0]['main_pid']
        subprocess.run(['systemctl', '--user', 'stop', '--no-block', unit], check=True, timeout=60)
        end = time.monotonic() + 10
        while rs.unit_state(unit) != 'deactivating':
            self.assertLess(time.monotonic(), end, f'{unit} does not stop: {rs.unit_state(unit)}')
            time.sleep(0.05)
        self.assertTrue(alive(main))
        result = self.tool('--free', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'stopped {unit}', result.stdout)
        self.assertEqual(run.wait(timeout=30), 0)
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])

    def test_free_waits_for_a_scope_that_systemd_run_still_makes(self):
        # systemd-run starts 2 seconds late, so the main process is in no scope at first.
        fake = os.path.join(self.home, 'bin')
        os.makedirs(fake)
        path = os.path.join(fake, 'systemd-run')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(f'#!/bin/sh\nsleep 2\nexec {shlex.quote(shutil.which("systemd-run", path=REAL_PATH))} "$@"\n')
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        self.env['PATH'] = fake + os.pathsep + REAL_PATH
        run = self.start('sleep', '60')
        state = self.until(lambda s: self.held(s) and self.held(s)[0].get('main_pid'), 'the run did not start')
        unit = self.held(state)[0]['unit']
        self.assertEqual(rs.unit_state(unit), 'inactive')
        result = self.tool('--free', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'stopped {unit}', result.stdout)
        self.assertEqual(run.wait(timeout=10), -signal.SIGTERM)

    def test_free_ends_a_stopped_run(self):
        # A run that ^Z stopped. The command ends with the scope, and run-slot must go on to see it.
        run = self.start('sleep', '60')
        state = self.until(lambda s: self.in_scope(s) == 1, 'the run is in no scope')
        os.kill(self.held(state)[0]['main_pid'], signal.SIGSTOP)
        run.send_signal(signal.SIGSTOP)
        result = self.tool('--free', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(run.wait(timeout=10), -signal.SIGTERM)

    def test_free_ends_the_run_with_the_signal_of_the_stop(self):
        run = self.start('sleep', '60')
        self.until(lambda s: self.in_scope(s) == 1, 'the run is in no scope')
        result = self.tool('--free', '1', '--pid', str(run.pid))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(run.wait(timeout=10), -signal.SIGTERM)

    def older_run(self, leak=True):
        """Starts a run as an older run-slot made it. That run-slot execs the command and passes the
        slot lock to it and to its children. With leak, a child moves to a scope of its own and keeps
        the slot descriptor. Returns the run, the lock and the pids of the children that leaked."""
        old = ('import fcntl, json, os, sys, time\n'
               'directory, lock = sys.argv[1], os.path.join(sys.argv[1], "build.lock")\n'
               'fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)\n'
               'fcntl.flock(fd, fcntl.LOCK_EX)\n'
               'os.set_inheritable(fd, True)\n'
               'with open(f"/proc/{os.getpid()}/stat") as f:\n'
               '    start = int(f.read().rsplit(")", 1)[-1].split()[19])\n'
               'unit = f"run-slot-1-{os.getpid()}-{start}.scope"\n'
               'command = ["sh", "-c", sys.argv[2]]\n'
               'with open(os.path.join(directory, "slot.1.json"), "w") as f:\n'
               '    json.dump({"pid": os.getpid(), "pid_start": start, "unit": unit, "command": command,\n'
               '               "cwd": os.getcwd(), "since": time.time(), "holder": "old", "exclusive": False}, f)\n'
               'os.execvp("systemd-run", ["systemd-run", "--user", "--scope", "--quiet", "--collect",\n'
               '          "--unit", unit, "--", *command])\n')
        os.makedirs(self.dir)
        script = 'systemd-run --user --scope --quiet --collect sleep 60 & sleep 60' if leak else 'sleep 60'
        run = subprocess.Popen([sys.executable, '-I', '-c', old, self.dir, script], env=self.env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(run)
        state = self.until(lambda s: self.in_scope(s) == 1, 'the older run is in no scope')
        self.assertEqual(self.held(state)[0]['holder'], 'old')
        self.assertIsNone(self.held(state)[0]['main_pid'])
        unit, lock = state['slots'][0]['unit'], os.path.join(self.dir, 'build.lock')
        end = time.monotonic() + 30
        while leak and not [pid for pid in rs.open_pids(lock) if unit_of(pid) not in ('', unit)]:
            self.assertLess(time.monotonic(), end, 'the child did not leave the scope')
            time.sleep(0.1)
        # The leaked child holds the slot until it ends.
        leaked = [pid for pid in rs.lock_holders(lock) if unit_of(pid) not in ('', unit)]
        self.addCleanup(lambda: [os.kill(pid, signal.SIGTERM) for pid in leaked if alive(pid)])
        return run, lock, leaked

    def test_free_names_a_process_that_holds_the_lock_of_an_older_run(self):
        run, _, leaked = self.older_run()
        result = self.tool('--free', '1')
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"still held after the stop, by pid {', '.join(map(str, leaked))}.", result.stderr)
        run.wait(timeout=10)
        for pid in leaked:
            os.kill(pid, signal.SIGTERM)
        self.until(lambda s: s['slots'][0]['state'] == 'free', 'the slot is not free after the last holder ended')

    def test_free_names_a_holder_of_an_older_run_in_a_pid_namespace(self):
        # There, /proc/locks leaves out the line of a taker that ended.
        run, lock, leaked = self.older_run()
        owners = rs.flock_owners
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(rs, 'in_first_pid_namespace', return_value=False), \
                mock.patch.object(rs, 'flock_owners', side_effect=lambda path: [p for p in owners(path) if alive(p)]), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(rs.free(self.dir, 1), 1)
        self.assertIn(f"still held after the stop, by pid {', '.join(map(str, leaked))}.", err.getvalue())
        run.wait(timeout=10)

    def test_free_in_a_pid_namespace_ignores_a_process_that_takes_the_freed_slot(self):
        run, lock, _ = self.older_run(leak=False)
        owners, stop = rs.flock_owners, rs.systemctl
        code = ('import fcntl, os, sys, time\n'
                'fcntl.flock(os.open(sys.argv[1], os.O_RDWR), fcntl.LOCK_EX)\n'
                'time.sleep(60)\n')
        taker = []

        def stop_then_take(*args, **kwargs):
            # A plain flock takes the slot as soon as the stop frees it.
            status = stop(*args, **kwargs)
            taker.append(subprocess.Popen([sys.executable, '-I', '-c', code, lock]))
            self.procs.append(taker[0])
            end = time.monotonic() + 10
            while taker[0].pid not in rs.lock_holders(lock):
                self.assertLess(time.monotonic(), end, 'the plain flock took no lock')
                time.sleep(0.05)
            return status

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(rs, 'in_first_pid_namespace', return_value=False), \
                mock.patch.object(rs, 'flock_owners', side_effect=lambda path: [p for p in owners(path) if alive(p)]), \
                mock.patch.object(rs, 'systemctl', side_effect=stop_then_take), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(rs.free(self.dir, 1), 0)
        self.assertEqual(err.getvalue(), '')
        self.assertEqual(len(taker), 1)
        run.wait(timeout=10)

    def test_free_continues_a_systemctl_that_a_stopped_run_slot_waits_for(self):
        # The command ends, and its child takes 3 seconds to end after SIGTERM. Meanwhile ^Z stops
        # run-slot and the systemctl that stops the scope.
        code = ('import subprocess, time\n'
                'subprocess.Popen(["sh", "-c", "trap \'sleep 3; exit 0\' TERM; while :; do sleep 0.1; done"],\n'
                '                 start_new_session=True)\n'
                'time.sleep(1)\n')
        run = self.start(sys.executable, '-I', '-c', code)
        end, stop = time.monotonic() + 30, None
        while stop is None:
            self.assertLess(time.monotonic(), end, 'run-slot does not stop the leftovers')
            for child in children_of(run.pid):
                try:
                    with open(f'/proc/{child}/cmdline', encoding='utf-8') as f:
                        if f.read().split('\0')[:3] == ['systemctl', '--user', 'stop']:
                            stop = child
                except OSError:
                    pass
            time.sleep(0.02)
        os.kill(stop, signal.SIGSTOP)
        self.addCleanup(lambda: alive(stop) and os.kill(stop, signal.SIGCONT))
        run.send_signal(signal.SIGSTOP)
        result = self.tool('--free', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(run.wait(timeout=30), 0)
        self.assertEqual([slot['state'] for slot in self.status()['slots']], ['free', 'free'])


if __name__ == '__main__':
    unittest.main()
