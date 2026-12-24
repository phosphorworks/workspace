# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests of the download steps of .github/workflows/cpp-ci.yml: "Download CPM.cmake", "Configure" and the RETRY
script. Each test runs the text of the step from the workflow with bash, against a server on 127.0.0.1 that gives one
planned answer to each request. Programs in front of PATH send the URL of CPM.cmake to that server and shorten the
waits. It needs PyYAML, curl and cmake.

  python3 -I tools/test_cpp_ci.py
"""

import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

import yaml

WORKFLOW = yaml.safe_load((Path(__file__).resolve().parent.parent / '.github/workflows/cpp-ci.yml').read_text())
STEPS = {step['name']: step for step in WORKFLOW['jobs']['build']['steps']}

CPM = b'message(STATUS "CPM.cmake is loaded")\n'
CPM_PATH = '/cpm-cmake/CPM.cmake/releases/download/v1.2.3/CPM.cmake'


def archive():
    """A .tar.gz with one directory that holds one file."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as tar:
        info = tarfile.TarInfo('thing-1/thing.txt')
        info.size = 5
        tar.addfile(info, io.BytesIO(b'thing'))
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


class Retry(Steps):
    def run_retry(self, failures):
        self.program('install', f'echo "$@" >> calls; [ "$(wc -l < calls)" -gt {failures} ]')
        result = self.bash('bash -c "$RETRY" retry install -y "a b"', RETRY=WORKFLOW['env']['RETRY'])
        return result.returncode, (self.repo / 'calls').read_text().splitlines()

    def test_the_first_success_ends_it(self):
        self.assertEqual(self.run_retry(1), (0, ['-y a b'] * 2))

    def test_three_failures_fail(self):
        self.assertEqual(self.run_retry(9), (1, ['-y a b'] * 3))


if __name__ == '__main__':
    unittest.main()
