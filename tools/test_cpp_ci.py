# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests of the download steps of .github/workflows/cpp-ci.yml: "Download CPM.cmake", "Configure" and the RETRY
script, and of the downloads in the template of a pin file. Each test runs the text of the step from the workflow with
bash, against a server on 127.0.0.1 that gives one planned answer to each request. Programs in front of PATH send the
URL of CPM.cmake to that server and shorten the waits. The template runs with cmake -P, with the addresses, the hashes
and the waits replaced in its text. "Trim the compiler cache" runs on a small build with a real cache. The steps that
delete caches run with node on a list of caches in memory. The tests need PyYAML, curl, cmake, gcc, ninja, ccache and
node.

  python3 -I tools/test_cpp_ci.py
"""

import hashlib
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = yaml.safe_load((ROOT / '.github/workflows/cpp-ci.yml').read_text())
PIN_TEMPLATE = ROOT / 'templates/common/cmake/@PROJECT@Dependencies.cmake.in'
STEPS = {step['name']: step for step in WORKFLOW['jobs']['build']['steps']}

CPM = b'message(STATUS "CPM.cmake is loaded")\n'
CPM_PATH = '/cpm-cmake/CPM.cmake/releases/download/v1.2.3/CPM.cmake'


def archive(name='thing-1/thing.txt', content=b'thing'):
    """A .tar.gz that holds one file."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as tar:
        info = tarfile.TarInfo(name)
        info.size = len(content)
        tar.addfile(info, io.BytesIO(content))
    return out.getvalue()


class Server(http.server.ThreadingHTTPServer):
    """Gives the answers of `plan` in order, and the last one again after that. An answer is the bytes of a file, an
    HTTP status, 'stall' (no answer), or 'cut' (the connection closes before the end of the file)."""
    daemon_threads = True

    def __init__(self, plan):
        self.plan = list(plan)
        self.requests = []
        self.done = threading.Event()
        super().__init__(('127.0.0.1', 0), Handler)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        server.requests.append(self.path)
        answer = server.plan.pop(0) if len(server.plan) > 1 else server.plan[0]
        if answer == 'stall':
            server.done.wait(60)
            self.close_connection = True
        elif answer == 'cut':
            self.send_response(200)
            self.send_header('Content-Length', '1000')
            self.end_headers()
            self.wfile.write(b'part')
        elif isinstance(answer, int):
            self.send_error(answer)
        else:
            self.send_response(200)
            self.send_header('Content-Length', str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

    def log_message(self, *args):
        pass


class Steps(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / 'repo'
        self.bin = self.tmp / 'bin'
        for directory in (self.repo / 'cmake', self.bin, self.tmp / 'runner'):
            directory.mkdir(parents=True)
        # The waits between two tries are not under test.
        self.program('sleep', 'echo "$1" >> "$SLEEPS"')

    def program(self, name, body):
        path = self.bin / name
        path.write_text(f'#!/bin/bash\n{body}\n')
        path.chmod(0o755)

    def serve(self, *plan):
        server = Server(plan)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.done.set)
        return server, f'http://127.0.0.1:{server.server_port}'

    def bash(self, script, *args, **env):
        # The proxy of a user does not get the requests to the test server.
        clean = {k: v for k, v in os.environ.items() if not k.lower().endswith('_proxy')}
        return subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', script, *args],
                              cwd=self.repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120,
                              env={**clean, 'PATH': f'{self.bin}:{os.environ["PATH"]}', 'LC_ALL': 'C',
                                   'RUNNER_TEMP': str(self.tmp / 'runner'), 'SLEEPS': str(self.tmp / 'sleeps'), **env})


class DownloadCpm(Steps):
    def setUp(self):
        super().setUp()
        self.file = self.repo / '.cache/cpm/cpm/CPM_1.2.3.cmake'
        self.pin(hashlib.sha256(CPM).hexdigest())

    def pin(self, sha256):
        (self.repo / 'cmake/AppDependencies.cmake').write_text(
            f'set(APP_CPM_VERSION "1.2.3")\nset(APP_CPM_SHA256 "{sha256}")\n')

    def run_step(self, forge):
        curl = shutil.which('curl')
        # A second --max-time replaces the one of the step.
        self.program('curl', f'exec {curl} "${{@/#https:\\/\\/github.com/{forge}}}" --max-time 2')
        return self.bash(STEPS['Download CPM.cmake']['run'], PIN_FILE='cmake/AppDependencies.cmake')

    def check_recovers(self, first):
        server, forge = self.serve(first, CPM)
        result = self.run_step(forge)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(server.requests, [CPM_PATH] * 2, result.stdout)
        self.assertEqual(self.file.read_bytes(), CPM)

    def check_fails_at_once(self, answer, message):
        server, forge = self.serve(answer)
        result = self.run_step(forge)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(len(server.requests), 1, result.stdout)
        self.assertIn(message, result.stdout)
        self.assertFalse(self.file.exists())

    def test_a_stalled_request_is_tried_again(self):
        self.check_recovers('stall')

    def test_a_broken_transfer_is_tried_again(self):
        self.check_recovers('cut')

    def test_a_server_fault_is_tried_again(self):
        self.check_recovers(503)

    def test_it_recovers_from_a_403(self):
        # GitHub refuses for a moment.
        self.check_recovers(403)

    def test_a_refused_connection_is_tried_five_times(self):
        server = Server([CPM])
        server.server_close()
        result = self.run_step(f'http://127.0.0.1:{server.server_port}')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('Try 5 of 5 failed (curl exit code 7', result.stdout)
        self.assertIn('in 5 tries', result.stdout)
        self.assertFalse(self.file.exists())

    def test_a_wrong_hash_fails_at_once(self):
        self.check_fails_at_once(b'other', 'does not match its pin')

    def test_a_404_fails_at_once(self):
        self.check_fails_at_once(404, 'HTTP status 404')

    def test_a_cached_file_is_not_downloaded(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(CPM)
        server, forge = self.serve(500)
        result = self.run_step(forge)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(server.requests, [])

    def test_a_damaged_cached_file_is_replaced(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(CPM[:5])
        _, forge = self.serve(CPM)
        self.assertEqual(self.run_step(forge).returncode, 0)
        self.assertEqual(self.file.read_bytes(), CPM)

    def test_a_pin_file_without_cpm_downloads_nothing(self):
        (self.repo / 'cmake/AppDependencies.cmake').write_text('# No archives.\n')
        server, forge = self.serve(500)
        result = self.run_step(forge)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(server.requests, [])


class Configure(Steps):
    """A project that gets one pinned archive into .cache/cpm/thing, as CPM does: a directory that is there counts as
    the complete package."""
    def configure(self, *plan, limit=300, project=''):
        data = archive()
        server, forge = self.serve(*(data if answer == 'archive' else answer for answer in plan))
        (self.repo / 'CMakeLists.txt').write_text(f'''cmake_minimum_required(VERSION 3.24)
project(App LANGUAGES NONE)
include(FetchContent)
set(source "${{CMAKE_SOURCE_DIR}}/.cache/cpm/thing/1")
if(NOT EXISTS "${{source}}")
    FetchContent_Declare(thing URL "{forge}/thing.tar.gz" URL_HASH SHA256={hashlib.sha256(data).hexdigest()}
                         SOURCE_DIR "${{source}}")
    FetchContent_MakeAvailable(thing)
endif()
if(NOT EXISTS "${{source}}/thing.txt")
    message(FATAL_ERROR "The package is not complete")
endif()
{project}
''')
        (self.repo / 'CMakePresets.json').write_text(json.dumps({
            'version': 6, 'configurePresets': [{'name': 'dev', 'binaryDir': '${sourceDir}/build',
                                                'generator': 'Unix Makefiles'}]}))
        timeout = shutil.which('timeout')
        self.program('timeout', f'exec {timeout} "$1" {limit} "${{@:3}}"')
        return server, self.bash(STEPS['Configure']['run'], PRESET='dev')

    def check_recovers(self, *plan, **kwargs):
        server, result = self.configure(*plan, **kwargs)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('Try 1 of 3 failed on a network fault', result.stdout)
        self.assertEqual(len(server.requests), 2, result.stdout)

    def test_a_server_fault_configures_again(self):
        self.check_recovers(503, 'archive')

    def test_an_archive_recovers_from_a_403(self):
        self.check_recovers(403, 'archive')

    def test_a_broken_transfer_configures_again(self):
        self.check_recovers('cut', 'archive')

    def test_a_stalled_download_configures_again(self):
        self.check_recovers('stall', 'archive', limit=5)

    def test_a_server_that_stays_down_fails_after_three_tries(self):
        server, result = self.configure(503)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(len(server.requests), 3)
        self.assertIn('failed on a network fault in 3 tries', result.stdout)

    def test_a_404_fails_at_once(self):
        server, result = self.configure(404)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(server.requests), 1)
        self.assertNotIn('network fault', result.stdout)

    def test_a_wrong_hash_does_not_configure_again(self):
        # CMake itself downloads the file again some times, without a wait.
        _, result = self.configure(b'other')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('network fault', result.stdout)

    def test_an_error_of_the_project_fails_at_once(self):
        _, result = self.configure('archive', project='message(FATAL_ERROR "wrong")')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('network fault', result.stdout)


class PinFile(Steps):
    """The two downloads of a pin file, run as CMake scripts: CPM.cmake for a configure, and the archives for the
    script mode (PHOSPHOR_DEPS_FETCH)."""
    pin_file = PIN_TEMPLATE

    def text(self, forge):
        """The pin file with the server as the source of each download, and with short waits."""
        text = self.pin_file.read_text()
        for name, value in (('@abbr@', 'x'), ('@prefix@', 'x'), ('@PREFIX@', 'X')):
            text = text.replace(name, value)
        for old, new in (('https://github.com/cpm-cmake', f'{forge}/cpm-cmake'), ('TIMEOUT 60', 'TIMEOUT 2'),
                         ('-E sleep 5', '-E sleep 0')):
            self.assertIn(old, text)
            text = text.replace(old, new)
        return text

    def download_cpm(self, *plan):
        server, forge = self.serve(*(CPM if answer == 'good' else answer for answer in plan))
        text = self.text(forge)
        found = re.search(r'^( *)if\(NOT \w+_have STREQUAL (\w+)_SHA256\)\n.*?^\1endif\(\)\n *include\("\$\{(\w+)\}"\)\n',
                          text, re.M | re.S)
        function = re.search(r'^function\(\w+_download(?:_file)? url .*?^endfunction\(\)\n', text, re.M | re.S)
        self.files = self.repo / 'cache'
        (self.repo / 'part.cmake').write_text(
            f'{function[0]}set({found[3]} "{self.files}/CPM.cmake")\nset({found[2]}_VERSION "1.2.3")\n'
            f'set({found[2]}_SHA256 "{hashlib.sha256(CPM).hexdigest()}")\n{found[0]}')
        return server, self.bash('cmake -P part.cmake')

    def fetch_archives(self, *plan):
        # One archive for each pin: a phosphor-libs tree whose own fetch script downloads nothing.
        data = archive('phosphor-libs-1/cmake/PhosphorDependencies.cmake', b'message(STATUS "The nested script runs")')
        server, forge = self.serve(*(data if answer == 'good' else answer for answer in plan))
        text = re.sub(r'(_URL ")[^"]*', rf'\g<1>{forge}/a.tar.gz', self.text(forge))
        text = re.sub(r'(_DEP_\S+_SHA256 ")[^"]*', rf'\g<1>{hashlib.sha256(data).hexdigest()}', text)
        self.files = self.repo / 'archives'
        (self.repo / 'cmake/PinDependencies.cmake').write_text(text)
        return server, self.bash(f'cmake -DPHOSPHOR_DEPS_FETCH={self.files} -DPHOSPHOR_DEPS_FETCH_TESTS=ON '
                                 '-P cmake/PinDependencies.cmake')

    def downloads(self):
        """Each download with the text that shows its success."""
        yield self.download_cpm, 'CPM.cmake is loaded'
        if 'PHOSPHOR_DEPS_FETCH' in self.pin_file.read_text():
            yield self.fetch_archives, '.tar.gz: ok'

    def left(self):
        return [path.name for path in self.files.glob('*') if path.suffix != '.lock']

    def test_a_network_fault_is_tried_again(self):
        for download, success in self.downloads():
            for fault in ('stall', 'cut', 403, 503):
                with self.subTest(download=download.__name__, fault=fault):
                    _, result = download(fault, 'good')
                    self.assertEqual(result.returncode, 0, result.stdout)
                    self.assertIn(success, result.stdout)
                    self.assertEqual(result.stdout.count('Trying again'), 1, result.stdout)
                    self.assertEqual([name for name in self.left() if name.endswith('.part')], [])
                    shutil.rmtree(self.files)

    def check_fails(self, answer, requests, message):
        for download, _ in self.downloads():
            with self.subTest(download=download.__name__):
                server, result = download(answer)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(server.requests), requests, result.stdout)
                self.assertIn(message, result.stdout)
                self.assertEqual(self.left(), [])

    def test_a_server_that_stays_down_fails_after_three_tries(self):
        self.check_fails(503, 3, 'Could not download')

    def test_a_404_fails_at_once(self):
        self.check_fails(404, 1, 'Could not download')

    def test_a_wrong_hash_fails_at_once(self):
        self.check_fails(b'other', 1, 'does not match its pin')


class Retry(Steps):
    def run_retry(self, failures):
        self.program('install', f'echo "$@" >> calls; [ "$(wc -l < calls)" -gt {failures} ]')
        result = self.bash('bash -c "$RETRY" retry install -y "a b"', RETRY=WORKFLOW['env']['RETRY'])
        return result.returncode, (self.repo / 'calls').read_text().splitlines()

    def test_the_first_success_ends_it(self):
        self.assertEqual(self.run_retry(1), (0, ['-y a b'] * 2))

    def test_three_failures_fail(self):
        self.assertEqual(self.run_retry(9), (1, ['-y a b'] * 3))


@unittest.skipUnless(all(map(shutil.which, ('ccache', 'gcc', 'ninja'))), 'needs ccache, gcc and ninja')
class TrimCache(Steps):
    """The cache of main holds old.c, which the build does not have any more, and a.c. The build has a.c and b.c."""

    def make_old(self):
        hour = time.time() - 3600
        for path in self.cache.rglob('*'):
            if path.is_file():
                os.utime(path, (hour, hour))

    def setUp(self):
        super().setUp()
        self.cache = self.tmp / 'cache'
        self.env = {'CCACHE_DIR': str(self.cache), 'CCACHE_CONFIGPATH': str(self.tmp / 'none'), 'PRESET': 'dev',
                    'COMPILER_CACHE_LIMIT': '100'}
        for name in ('old', 'a', 'b'):
            (self.repo / f'{name}.c').write_text(f'int {name};\n')
        for name in ('old', 'a'):
            self.assertEqual(self.compile(name), 'miss')
        self.make_old()
        self.start()

    def compile(self, name):
        """Compile a file outside the build. Return if the cache had it."""
        log = self.tmp / 'log'
        log.unlink(missing_ok=True)
        result = self.bash(f'ccache gcc -c {name}.c -o "$RUNNER_TEMP/{name}.o"', CCACHE_STATSLOG=str(log), **self.env)
        self.assertEqual(result.returncode, 0, result.stdout)
        return 'miss' if 'cache_miss' in log.read_text() else 'hit'

    def start(self, clock=0):
        """What "Set up the compiler cache" writes, on a clock that is wrong by some seconds."""
        uptime = int(float(Path('/proc/uptime').read_text().split()[0]))
        (self.tmp / 'runner/ccache-start').write_text(f'{int(time.time()) + clock} {uptime}\n')

    def build(self, *targets, directory='build'):
        (self.repo / directory).mkdir()
        (self.repo / directory / 'build.ninja').write_text(
            'rule cc\n  command = cd .. && ccache gcc -c $src -o $dir/$out\n'
            + ''.join(f'build {name}.o: cc ../{name}.c\n  src = {name}.c\n  dir = {directory}\n' for name in 'ab')
            + 'build all: phony a.o b.o\ndefault all\n')
        result = self.bash('ninja -C "$@"', 'bash', directory, *targets, **self.env)
        self.assertEqual(result.returncode, 0, result.stdout)

    def trim(self, outcome='success', **env):
        result = self.bash(STEPS['Trim the compiler cache']['run'], BUILD_OUTCOME=outcome, **{**self.env, **env})
        self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout

    def check_keeps_all(self, message, **arguments):
        self.assertIn(f'The cache keeps its older entries: {message}', self.trim(**arguments))
        self.assertEqual([self.compile('old'), self.compile('a')], ['hit', 'hit'])

    def test_a_full_build_keeps_what_it_used(self):
        self.build()
        self.assertRegex(self.trim(), r'The cache keeps only what the last \d+ seconds used\.')
        self.assertEqual([self.compile(name) for name in ('a', 'b', 'old')], ['hit', 'hit', 'miss'])

    def big_files(self, prefix='big'):
        """80 entries of this run, 2.2 MB in all after the compression."""
        names = [f'{prefix}{number}' for number in range(80)]
        for name in names:
            text = ''.join(hashlib.sha256(f'{name} {i}'.encode()).hexdigest() for i in range(800))
            (self.repo / f'{name}.c').write_text(f'char text_{name}[] = "{text}";\n')
            self.compile(name)
        return names

    def size(self):
        return sum(path.stat().st_size for path in self.cache.rglob('*') if path.is_file())

    def test_a_cache_above_the_limit_is_cut_to_it(self):
        self.big_files()
        self.build()
        self.assertGreater(self.size(), 1_800_000)
        for outcome in ('success', 'failure'):
            with self.subTest(outcome=outcome):
                output = self.trim(outcome, COMPILER_CACHE_LIMIT='1')
                # Only after a full build is the size of the cache the size of a build.
                self.assertEqual('::warning title=The compiler cache is too small::' in output, outcome == 'success')
                self.assertLess(self.size(), 1_100_000)
                self.big_files()

    def test_a_cache_below_the_limit_loses_nothing_of_this_run(self):
        names = self.big_files()
        self.build()
        output = self.trim(COMPILER_CACHE_LIMIT='4')
        self.assertRegex(output, r'That is [23] MB of the 4 MB that this job can save\.')
        self.assertNotIn('::warning', output)
        self.assertEqual({self.compile(name) for name in names}, {'hit'})

    def test_a_stopped_build_above_the_limit_keeps_what_it_used(self):
        self.big_files('unused')
        self.make_old()
        names = self.big_files()
        for outcome in ('failure', 'cancelled'):
            with self.subTest(outcome=outcome):
                output = self.trim(outcome, COMPILER_CACHE_LIMIT='4')
                self.assertIn('the entries that this run did not use go first', output)
                self.assertNotIn('::warning', output)
                self.assertEqual({self.compile(name) for name in names}, {'hit'})
                self.assertEqual(self.compile('unused0'), 'miss')
                self.big_files('unused')
                self.make_old()
                self.big_files()

    def test_a_cache_above_the_limit_is_not_saved_when_nothing_was_built(self):
        self.big_files()
        for outcome, clock in (('skipped', 0), ('failure', 3600)):
            with self.subTest(outcome=outcome, clock=clock):
                self.start(clock)
                self.assertIn('so it is not saved', self.check_not_saved(outcome))

    def test_a_cache_that_cannot_be_cut_is_not_saved(self):
        self.big_files()
        self.program('ccache', 'exit 1')
        self.check_not_saved('failure')

    def check_not_saved(self, outcome):
        result = self.bash(STEPS['Trim the compiler cache']['run'], BUILD_OUTCOME=outcome,
                           **{**self.env, 'COMPILER_CACHE_LIMIT': '1'})
        self.assertEqual(result.returncode, 1, result.stdout)
        return result.stdout

    def test_an_object_list_that_cannot_be_read_keeps_all(self):
        self.build()
        self.program('wc', 'exit 1')
        self.check_keeps_all('the object files could not be checked')

    def test_the_build_directory_of_another_preset(self):
        self.build(directory='build-asan')
        self.trim(PRESET='asan')
        self.assertEqual([self.compile(name) for name in ('a', 'b', 'old')], ['hit', 'hit', 'miss'])

    def test_a_build_that_failed_or_stopped_keeps_all(self):
        self.build()
        for outcome in ('failure', 'cancelled', 'skipped', ''):
            self.check_keeps_all('the build did not succeed', outcome=outcome)

    def test_a_build_of_one_target_keeps_all(self):
        self.build('b.o')
        self.check_keeps_all('1 object files were not built')

    def test_no_build_directory_keeps_all(self):
        self.check_keeps_all('ninja names no object files')

    def test_a_clock_that_was_set_keeps_all(self):
        self.build()
        for clock in (-3600, 3600):
            self.start(clock)
            output = self.trim()
            moved = re.search(r'keeps its older entries: the clock moved by (-?\d+) seconds', output)
            self.assertTrue(moved, output)
            self.assertAlmostEqual(int(moved[1]), -clock, delta=5)
            self.assertEqual([self.compile('old'), self.compile('a')], ['hit', 'hit'])

    def test_no_time_of_the_start_keeps_all(self):
        self.build()
        (self.tmp / 'runner/ccache-start').unlink()
        self.check_keeps_all('the start of the run is not known')

    def save_limit(self, branch='main', jobs=4):
        """Run "Set up the compiler cache". Return the limit of what the job saves, in MB."""
        env = self.tmp / 'env'
        env.write_text('')
        result = self.bash(STEPS['Set up the compiler cache']['run'], BUILD_JOBS=str(jobs), CACHE_BRANCH=branch,
                           GITHUB_WORKSPACE=str(self.repo), GITHUB_ENV=str(env))
        self.assertEqual(result.returncode, 0, result.stdout)
        room, limit = (int(re.search(rf'^{name}=(\d+)M?$', env.read_text(), re.M)[1])
                       for name in ('CCACHE_MAXSIZE', 'COMPILER_CACHE_LIMIT'))
        # The build has room for a cache at its limit and for a full build of Phosphor, 1.25 GB.
        self.assertGreaterEqual(room, limit + 1250)
        return limit

    def test_main_and_one_release_branch_fit_the_10_gb(self):
        nix_limit = int(re.search(r'max_size = (\d+)M', next(
            step['run'] for step in WORKFLOW['jobs']['nix']['steps']
            if step['name'] == 'Open the compiler cache to the sandbox'))[1])
        for jobs in range(1, 5):
            build = jobs * (self.save_limit('main', jobs) + self.save_limit('v0.3', jobs))
            # Two systems on two branches, main's dependencies for two systems (400 MB each), and the archives.
            with self.subTest(jobs=jobs):
                self.assertLess(build + 2 * 2 * nix_limit + 2 * 400 + 100, 10_000)
        # One build of a PlasmaZones job uses 780 MB.
        self.assertGreater(self.save_limit('v3.7', 4), 850)

    def test_the_setup_writes_the_time_of_the_start(self):
        (self.tmp / 'runner/ccache-start').unlink()
        self.save_limit()
        self.build()
        self.trim()
        self.assertEqual([self.compile('b'), self.compile('old')], ['hit', 'miss'])


class CacheBranch(Steps):
    """Which branch's caches a run restores, saves and deletes, in the build job and in the Nix job."""

    JOBS = {'build': 'ccache-arch-dev', 'nix': 'nix-ccache-x86_64-linux'}

    def steps(self, job):
        return {step['name']: step for step in WORKFLOW['jobs'][job]['steps']}

    def condition(self, step):
        """The condition of a step, without the ${{ }} that GitHub makes optional."""
        return ' '.join(step['if'].removeprefix('${{').removesuffix('}}').split())

    def test_each_step_that_an_expression_reads_is_there_and_ran_before(self):
        for job in self.JOBS:
            ids = set()
            for step in WORKFLOW['jobs'][job]['steps']:
                with self.subTest(job=job, step=step['name']):
                    self.assertLessEqual(set(re.findall(r'\bsteps\.([\w-]+)\.', json.dumps(step))), ids)
                ids.add(step.get('id'))

    def test_the_restore_reads_the_branch_and_then_main(self):
        names = {'build': 'ccache-${{ matrix.distro }}-${{ inputs.preset }}', 'nix': 'nix-ccache-${{ matrix.system }}'}
        for job, name in names.items():
            with self.subTest(job=job):
                steps = self.steps(job)
                own, main = steps['Restore the compiler cache'], steps['Start from the compiler cache of main']
                save = steps['Save the compiler cache']
                self.assertEqual(steps['Choose the caches']['env']['NAME'], name)
                self.assertNotIn('if', own)
                self.assertEqual(own['with']['key'], '${{ env.COMPILER_CACHE_KEY }}')
                self.assertEqual(own['with']['restore-keys'], '${{ env.COMPILER_CACHE_PREFIX }}')
                self.assertEqual(self.condition(main), "env.CACHE_BRANCH != 'main' && "
                                                       "steps.ccache-restore.outputs.cache-matched-key == ''")
                self.assertEqual(main['with']['restore-keys'], f'{name}-main-')
                self.assertEqual(save['with']['key'], '${{ env.COMPILER_CACHE_KEY }}')
                self.assertEqual({step['with']['path'] for step in (own, main, save)}, {own['with']['path']})

    def test_only_a_run_that_saves_deletes_and_only_after_the_delete_it_saves(self):
        saves = "env.SAVE_CACHES == 'true'"
        archives = f"{saves} && steps.cpm-restore.outputs.cache-hit != 'true'"
        expected = {
            'build': {
                'Trim the compiler cache': "always() && steps.ccache-restore.outcome == 'success'",
                'Save the dependency archives': archives,
                'Delete the dependency archives of older pins': archives,
                'Delete the older compiler caches of the branch':
                    f"always() && {saves} && steps.trim.outcome == 'success'",
                'Save the compiler cache': f"always() && {saves} && steps.delete-older.outcome == 'success'",
            },
            'nix': {
                'Delete the older compiler caches of the branch':
                    f"always() && {saves} && steps.ccache-restore.outcome == 'success'",
                'Save the compiler cache': f"always() && {saves} && steps.delete-older.outcome == 'success'",
                # Only main has the dependencies of the Nix job.
                'Keep only the dependencies in the store':
                    "always() && github.event_name == 'push' && github.ref == 'refs/heads/main' && "
                    "steps.deps.outputs.key != '' && steps.deps-restore.outputs.hit-primary-key != 'true'",
                'Delete the dependencies of older pins': "always() && steps.deps-gc.outcome == 'success'",
                'Save the dependencies': "always() && steps.deps-delete.outcome == 'success'",
            },
        }
        for job, conditions in expected.items():
            changes = {name for name, step in self.steps(job).items()
                       if '/save@' in step.get('uses', '')
                       or 'deleteActionsCacheById' in step.get('with', {}).get('script', '')}
            self.assertLessEqual(changes, set(conditions))
            for name, condition in conditions.items():
                with self.subTest(job=job, step=name):
                    self.assertEqual(self.condition(self.steps(job)[name]), condition)

    def test_the_trim_never_fails_the_job(self):
        self.assertIs(STEPS['Trim the compiler cache']['continue-on-error'], True)

    # The GitHub API gives the caches of one ref (all refs without one) whose key starts with `key`.
    NODE = """
        const [script, caches, ref] = JSON.parse(require('fs').readFileSync(0, 'utf8'));
        const deleted = [];
        const actions = {
          getActionsCacheList: 'list',
          deleteActionsCacheById: async ({ cache_id }) => { deleted.push(cache_id); },
        };
        const github = {
          rest: { actions },
          paginate: async (_, query) => caches.filter(
            (c) => (!query.ref || c.ref === query.ref) && (!query.key || c.key.startsWith(query.key))),
        };
        const context = { ref, repo: { owner: 'o', repo: 'r' } };
        const run = Object.getPrototypeOf(async () => {}).constructor;
        new run('github', 'context', 'core', script)(github, context, { info() {} })
          .then(() => console.log(JSON.stringify(deleted)));
    """

    def choose(self, job, event, ref, base=''):
        out = self.tmp / 'env'
        out.write_text('')
        step = next(s for s in WORKFLOW['jobs'][job]['steps'] if s['name'] == 'Choose the caches')
        result = self.bash(step['run'], NAME=self.JOBS[job], GITHUB_ENV=str(out), GITHUB_EVENT_NAME=event,
                           GITHUB_REF=ref, GITHUB_BASE_REF=base, GITHUB_RUN_ID='7', GITHUB_RUN_ATTEMPT='1')
        self.assertEqual(result.returncode, 0, result.stdout)
        return dict(line.split('=', 1) for line in out.read_text().splitlines())

    def test_the_branch_and_who_saves(self):
        cases = [
            ('push', 'refs/heads/main', '', 'main', 'true'),
            ('push', 'refs/heads/v0.3', '', 'v0.3', 'true'),
            ('push', 'refs/heads/v3.10', '', 'v3.10', 'true'),
            ('pull_request', 'refs/pull/5/merge', 'main', 'main', 'false'),
            ('pull_request', 'refs/pull/5/merge', 'v0.3', 'v0.3', 'false'),
            # A stacked pull request.
            ('pull_request', 'refs/pull/5/merge', 'fix-v0.3', 'main', 'false'),
            ('push', 'refs/heads/v0.3-fix', '', 'main', 'false'),
            ('push', 'refs/tags/v0.3.1', '', 'main', 'false'),
            ('push', 'refs/tags/v0.3', '', 'main', 'false'),
            ('workflow_dispatch', 'refs/heads/v0.3', '', 'v0.3', 'false'),
            ('workflow_dispatch', 'refs/heads/main', '', 'main', 'false'),
        ]
        for job, name in self.JOBS.items():
            for event, ref, base, branch, save in cases:
                with self.subTest(job=job, event=event, ref=ref, base=base):
                    self.assertEqual(self.choose(job, event, ref, base), {
                        'SAVE_CACHES': save, 'CACHE_BRANCH': branch, 'COMPILER_CACHE_PREFIX': f'{name}-{branch}-',
                        'COMPILER_CACHE_KEY': f'{name}-{branch}-7-1'})

    def test_a_job_deletes_only_its_own_caches_of_its_own_branch(self):
        branches = ('main', 'v0.3', 'v0.30', 'v0.4')
        names = ('ccache-arch-dev', 'ccache-arch-clang-dev', 'nix-ccache-x86_64-linux', 'nix-ccache-aarch64-linux')
        caches = [{'key': f'{name}-{branch}-{run}-1', 'ref': f'refs/heads/{branch}'}
                  for name in names for branch in branches for run in (5, 6)]
        caches += [{'key': f'{kind}-{pin}', 'ref': f'refs/heads/{branch}'}
                   for kind in ('cpm', 'nix-deps-x86_64-linux', 'nix-deps-aarch64-linux')
                   for branch in branches for pin in ('old', 'new')]
        for number, cache in enumerate(caches):
            cache.update(id=number, size_in_bytes=1)
        expected = {
            'Delete the dependency archives of older pins': lambda branch, name: {'cpm-old'},
            'Delete the older compiler caches of the branch':
                lambda branch, name: {f'{name}-{branch}-{run}-1' for run in (5, 6)},
            'Delete the dependencies of older pins': lambda branch, name: {'nix-deps-x86_64-linux-old'},
        }
        ran = []
        for job, name in self.JOBS.items():
            for step in WORKFLOW['jobs'][job]['steps']:
                if 'deleteActionsCacheById' not in step.get('with', {}).get('script', ''):
                    continue
                # Only main has the dependencies of the Nix job.
                own = ('main',) if step['name'] == 'Delete the dependencies of older pins' else ('main', 'v0.3')
                for branch in own:
                    ref = f'refs/heads/{branch}'
                    env = {**self.choose(job, 'push', ref), 'CPM_KEY': 'cpm-new', 'KEEP': 'nix-deps-x86_64-linux-new',
                           'PREFIX': 'nix-deps-x86_64-linux-'}
                    result = subprocess.run(['node', '-e', self.NODE], text=True, capture_output=True, timeout=60,
                                            input=json.dumps([step['with']['script'], caches, ref]),
                                            env={**os.environ, **env})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    deleted = {(caches[number]['ref'], caches[number]['key']) for number in json.loads(result.stdout)}
                    with self.subTest(step=step['name'], job=job, branch=branch):
                        self.assertEqual(deleted, {(ref, key) for key in expected[step['name']](branch, name)})
                ran.append(step['name'])
        self.assertEqual(sorted(ran), sorted([*expected, 'Delete the older compiler caches of the branch']))


if __name__ == '__main__':
    unittest.main()
