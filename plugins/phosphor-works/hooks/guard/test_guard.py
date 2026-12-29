#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Cases for the guard. Run: python3 -I test_guard.py"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core  # noqa: E402
import guard  # noqa: E402
from repos import afterglow, default, lambent, phosphor, plasmazones, workspace  # noqa: E402

UID = os.getuid()
RUN = f'/run/user/{UID}'


def git(*args, cwd=None):
    subprocess.run(['git', *args], check=True, cwd=cwd, capture_output=True)


def git_repo(path, branch='feat'):
    """A repository at PATH with one commit, on BRANCH."""
    os.makedirs(path, exist_ok=True)
    git('init', '-q', '-b', 'main', path)
    git('-C', path, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'x')
    if branch != 'main':
        git('-C', path, 'checkout', '-q', '-b', branch)
    return path


class Case(unittest.TestCase):
    """Rules of one repository, checked from a temporary repository on a feature branch."""

    repo = default

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = git_repo(os.path.join(cls.tmp.name, 'project'))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def guard(self, tool='Bash'):
        return core.Guard(self.repo, self.root, tool)

    def msg(self, key):
        return self.guard().message(key)

    def blocked(self, command, message=None, cwd=None, tool='Bash'):
        got = self.guard(tool).bash(command, cwd or self.root)
        self.assertIsNotNone(got, f'not blocked: {command!r}')
        if message is not None:
            self.assertEqual(got, message, command)

    def allowed(self, command, cwd=None, tool='Bash'):
        self.assertIsNone(self.guard(tool).bash(command, cwd or self.root), command)


class SharedRules(Case):
    """The core rules, against the default repository."""

    def test_sudo(self):
        self.blocked('sudo pacman -S glslang', self.msg('sudo'))
        self.blocked('cd build && sudo make install', self.msg('sudo'))
        for c in ('su -c ls', 'sudoedit /etc/x', 'pkexec ls', 'run0 ls', 'doas ls', 'nice -n 5 sudo ls',
                  'systemd-run --user --scope -p MemoryMax=6G sudo ls'):
            self.blocked(c, self.msg('sudo'))
        self.allowed("grep -n 'a|sudo' file")

    def test_install(self):
        for c in ('cmake --install build', 'cmake --build build --target install', 'cmake --build build -t uninstall',
                  'cmake --build build --target install/strip', 'make install', 'make uninstall', 'gmake install',
                  'ninja -C build install/local', 'cmake -P build/cmake_install.cmake',
                  'DESTDIR=~/stage cmake --install build', 'cmake --install build --prefix stage'):
            self.blocked(c, self.msg('install'))
        for c in ('cmake --install build --prefix /tmp/pz', 'DESTDIR=/tmp/stage cmake --install build',
                  'DESTDIR=/var/tmp/stage cmake --install build', 'make DESTDIR=/tmp/stage install',
                  'cmake -DCMAKE_INSTALL_PREFIX=/tmp/p -P build/cmake_install.cmake',
                  'run-slot cmake --build build --parallel 6', 'run-slot make test', 'run-slot ninja -C build'):
            self.allowed(c)

    def test_run_slot(self):
        M = self.msg('run_slot')
        for c in ('cmake --build build', 'cmake --build --preset dev -j12', 'cmake --workflow --preset dev',
                  'ctest', 'ctest --test-dir build --output-on-failure', 'ctest -V --test-dir build', 'ctest -R help',
                  'ninja', 'ninja -C build', 'ninja -C build -t clean', 'ninja -C build -t recompact',
                  'ninja -dexplain -C build',
                  'make', 'make -j8', 'make test', 'gmake -C build', 'make -fnotice.mk', 'make -jn', 'make -Onone',
                  'bash -c "cmake --build build"', "sh -c 'ctest --test-dir build'",
                  "bash -c 'run-slot cmake --build build && ctest --test-dir build'",
                  "run-slot bash -c 'cmake --build build' && ctest --test-dir build",
                  'run-slot --status && cmake --build build',
                  'run-slot --free 1 && cmake --build build',
                  'DESTDIR=/tmp/s cmake --build build',
                  'DESTDIR=/tmp/s cmake --build build --target install all',
                  'DESTDIR=/tmp/stage cmake --build build --clean-first --target install',
                  'DESTDIR=/tmp/s ninja -C build', 'DESTDIR=/tmp/s ninja -C build all install',
                  'DESTDIR=/tmp/s make all', 'cmake --build build --target foo -- --help'):
            self.blocked(c, M)
        for c in ('workspace/tools/run-slot cmake --build --preset dev -j12',
                  '../workspace/tools/run-slot cmake --workflow --preset dev',
                  '/home/user/workspace/tools/run-slot ninja -C build',
                  './tools/run-slot make -j8',
                  'RUN_SLOT_HOLDER="aster: x" ../workspace/tools/run-slot --exclusive ctest --test-dir build',
                  'timeout 60 tools/run-slot ctest --test-dir build',
                  'tools/run-slot timeout 60 ctest --test-dir build',
                  'env RUN_SLOT_HOLDER=x tools/run-slot cmake --build build',
                  "run-slot bash -c 'cmake --build build && ctest --test-dir build'",
                  "run-slot sh -c 'ninja -C build && ctest --test-dir build'",
                  'run-slot bash -c \'bash -c "cmake --build build"\'',
                  'run-slot', 'run-slot -h', 'run-slot --status', 'run-slot --status --json',
                  'run-slot --free=1', 'workspace/tools/run-slot --free 1',
                  'workspace/tools/run-slot --free 1 --pid 123', 'workspace/tools/run-slot --help',
                  'cmake --preset dev', 'cmake -B build -S .', 'cmake --version', 'cmake -P script.cmake',
                  'cmake --build --help', 'cmake --build --list-presets', 'cmake --workflow --list-presets',
                  'ctest -N', 'ctest --test-dir build -N', 'ctest --show-only', 'ctest --show-only=json-v1',
                  'ctest --list-presets', 'ctest --help', 'ctest --version',
                  'ninja --version', 'ninja --help', 'ninja -h', 'ninja -n', 'ninja -nj4', 'ninja -C build -n',
                  'ninja -C build -vn', 'ninja --dry-run', 'ninja -t list', 'ninja -tlist',
                  'ninja -vtcompdb-targets', 'ninja -C build -t targets', 'ninja -C build -t query foo',
                  'ninja -C build -t compdb',
                  'make -n', 'make -nj4', 'make -C build -n', 'make --dry-run', 'make -q', 'make --help', 'make -h',
                  'make --version', 'make -sn', 'gmake -n',
                  'DESTDIR=/tmp/stage cmake --build build --target install',
                  'DESTDIR=/tmp/stage cmake --build build -t install/fast -j4',
                  'DESTDIR=/tmp/stage ninja -C build install',
                  'DESTDIR=/tmp/stage ninja -vC build install',
                  'make -j 8 DESTDIR=/tmp/stage install',
                  'DESTDIR=/tmp/stage make -sC build install',
                  'DESTDIR=/tmp/stage make -sj 8 install'):
            self.allowed(c)
        # Precedence: install, sudo and git rules still fire before or inside run-slot
        for c in ('run-slot cmake --install build', 'cmake --build build --target install',
                  'run-slot cmake --build build --target install', "run-slot bash -c 'cmake --install build'"):
            self.blocked(c, self.msg('install'))
        for c in ('run-slot sudo make', 'sudo run-slot --status'):
            self.blocked(c, self.msg('sudo'))
        self.blocked('run-slot git push --force origin feat', self.msg('push'))

    def test_uninstall_always_blocked(self):  # decision 2
        for c in ('make uninstall', 'DESTDIR=/tmp/s make uninstall', 'ninja uninstall',
                  'cmake --build build --target uninstall', 'DESTDIR=/tmp/s cmake --build build --target=uninstall'):
            self.blocked(c, self.msg('install'))

    def test_destdir_from_own_words(self):  # decision 3
        self.allowed('DESTDIR=/tmp/s cmake --install build')
        self.allowed('env DESTDIR=/tmp/s cmake --install build')
        self.blocked('echo DESTDIR=/tmp/s; cmake --install build', self.msg('install'))
        self.blocked('export DESTDIR=/tmp/s; cmake --install build', self.msg('install'))
        self.blocked('DESTDIR=/tmp/s true; cmake --install build', self.msg('install'))
        self.blocked('DESTDIR=$STAGE cmake --install build', self.msg('install'))

    def test_kill(self):
        self.blocked('pkill -f plasmazonesd', self.msg('pkill'))
        self.blocked('then killall kwin_wayland', self.msg('pkill'))
        for c in ('killall5 -9', 'skill afterglow', 'timeout 5 pkill x', 'valgrind pkill x'):
            self.blocked(c, self.msg('pkill'))
        self.allowed('pgrep -a plasmazonesd')
        self.allowed('kill 12345')

    def test_pgrep_kill(self):  # decision 1
        for c in ('kill $(pgrep -f plasmazonesd)', 'pgrep -f kwin | xargs kill', 'kill $(pgrep afterglow)',
                  'kill `pidof afterglow`', 'pidof x | xargs kill -9', 'for p in $(pgrep x); do kill $p; done',
                  'kill -9 $(echo $(pgrep x))'):
            self.blocked(c, self.msg('pgrep_kill'))
        self.allowed('pgrep -a afterglow; kill 4242')
        self.allowed('pgrep -f x; kill 4242')
        self.allowed('kill %1')

    def test_reading(self):
        self.blocked('echo $(echo $(sudo ls))', self.msg('sudo'))  # nested substitutions
        self.blocked('echo "`sudo ls`"', self.msg('sudo'))
        self.allowed("echo '$(sudo ls)'")
        self.allowed('echo hi # sudo ls')
        self.allowed("echo hi # it's a comment\necho done")
        self.blocked("echo hi # it's a comment\nsudo ls", self.msg('sudo'))
        self.blocked('bash -c "sudo ls"', self.msg('sudo'))
        self.blocked('bash -lc "sudo ls"', self.msg('sudo'))
        self.blocked('dash -c "pkill x"', self.msg('pkill'))
        self.blocked('eval "sudo ls"', self.msg('sudo'))
        self.blocked('gdb --args sudo ls', self.msg('sudo'))
        self.blocked('rr record -n pkill x', self.msg('pkill'))
        self.blocked('lldb -- pkill x', self.msg('pkill'))
        self.allowed("git commit -F - <<'EOF'\nsudo pkill everything\nEOF")
        self.allowed('echo "unbalanced')

    def test_git_add(self):
        self.blocked('git add -A', self.msg('broad'))
        self.blocked('git add .', self.msg('broad'))
        self.blocked('git commit -am "x"', self.msg('broad'))
        self.blocked('git add -f build/foo', self.msg('local'))
        self.blocked('git add .claude/audit-state.json', self.msg('local'))
        self.blocked('git add .agents/agents/cpp-qt-reviewer.md', self.msg('local'))
        self.blocked('git add .agents/rules/lessons-qml.md', self.msg('local'))
        self.blocked('git add .agents/rules/claude-mux.md', self.msg('local'))
        self.blocked('git add build-asan/x.o', self.msg('local'))
        self.blocked('git add src/__pycache__/x.pyc', self.msg('local'))
        self.allowed('git add .claude/hooks/guard.py .claude/settings.json')
        self.allowed('git add .agents/hooks.json .agents/skills.json .agents/rules/conventions.md')
        self.allowed('git add data/build-inspector.luau')
        self.blocked('git add build/foo', self.msg('local'))
        self.blocked('git add build-relwithdebinfo/x', self.msg('local'))
        self.blocked('git add build_asan/x.o', self.msg('local'))
        self.blocked('git add build', self.msg('local'))
        self.blocked('git add ../plasmazones/build/x.cpp', self.msg('local'))
        self.blocked('git add /src/afterglow/build-asan/x.o', self.msg('local'))
        self.blocked('git add .claude/worktrees/pr1/build/x.cpp', self.msg('local'))
        self.blocked('git add ../.worktrees/set/afterglow/build/x.o', self.msg('local'))
        # A skill called build is a source directory, not a build tree
        self.allowed('git add plugins/phosphor-works/skills/build/SKILL.md')
        self.allowed('git add plugins/afterglow/skills/build/SKILL.md plugins/plasmazones/skills/build')
        self.allowed('git add skills/build/SKILL.md')
        self.allowed('git commit -m "fix: add -A handling"')
        self.allowed("git commit -F - <<'EOF'\ngit add -A\nEOF")

    def test_git_add_pathspec_from_file(self):
        """A pathspec file gets the checks of paths on the command line. Standard input cannot be read."""
        lists = os.path.join(self.root, 'lists')
        os.makedirs(lists, exist_ok=True)
        for name, text in (('names', 'src/a.cpp\nsrc/b.cpp\n'), ('dot', 'src/a.cpp\n.\n'), ('star', '*\n'),
                           ('local', 'build/x.o\n'), ('nul', 'src/a.cpp\0src/b.cpp\0')):
            with open(os.path.join(lists, name), 'w') as f:
                f.write(text)
        self.allowed('git add --pathspec-from-file=lists/names')
        self.allowed(f'git add --pathspec-from-file {lists}/names')
        self.allowed('git add --pathspec-from-file=lists/nul --pathspec-file-nul')
        self.blocked("printf '.\\n' > lists/new && git add --pathspec-from-file=lists/new", self.msg('pathspec_file'))
        # The line may write the list before git add reads it, and the guard reads it before the line runs. So a
        # list that another command of the line names is refused, also when an old copy of the file exists.
        listing = 'git ls-files -m '
        for writes in (listing + '> lists/names', listing + '>lists/names', listing + '>> lists/names',
                       listing + '&>lists/names', listing + '&>> lists/names', listing + '>| lists/names',
                       listing + '2>lists/names', listing + '| tee lists/names', 'cp lists/dot lists/names',
                       'mv lists/dot lists/names', 'sort -o lists/names lists/dot', 'sort --output=lists/names lists/dot',
                       listing + '> "$PWD/lists/names"', 'cat lists/names'):
            for join in (' && ', '; ', '\n'):
                command = f'{writes}{join}git add --pathspec-from-file=lists/names'
                self.blocked(command, self.msg('pathspec_file'))
        # A list named in an assignment value may be written through the variable or by the command.
        self.blocked('OUT=names ./gen.sh && git add --pathspec-from-file=lists/names', self.msg('pathspec_file'))
        self.blocked('L=lists/names; cp x $L; git add --pathspec-from-file=lists/names', self.msg('pathspec_file'))
        # A commit message or a here-document that names the list is text, not a write.
        self.allowed('git add --pathspec-from-file=lists/names && git commit -m "chore: stage the names"')
        self.allowed('git add --pathspec-from-file=lists/names && git commit --message="names" -q')
        self.allowed('git add --pathspec-from-file=lists/names && git commit -F - <<EOF\nstage names\nEOF')
        # The guard reads what git reads, or calls the list broad: a quoted line (git unquotes it), a list larger
        # than the guard reads, a relative list where git may run in more than one directory.
        for name, text in (('quoted', '"build/x.o"\n'), ('large', 'src/a.cpp\n' * 120000)):
            with open(os.path.join(lists, name), 'w') as f:
                f.write(text)
        self.blocked('git add --pathspec-from-file=lists/quoted', self.msg('broad'))
        self.blocked('git add --pathspec-from-file=lists/large', self.msg('broad'))
        self.blocked(f'env -C {lists} true; git add --pathspec-from-file=names', self.msg('broad'))
        self.blocked('git add --pathspec-from-file=lists/names && git add --pathspec-from-file lists/names',
                     self.msg('pathspec_file'))
        # Only a regular file is read: /dev/stdin is the hook's own input, and a FIFO would hang the hook.
        self.blocked('git add --pathspec-from-file=/dev/stdin', self.msg('broad'))
        fifo = os.path.join(lists, 'fifo')
        if not os.path.exists(fifo):
            os.mkfifo(fifo)
        self.blocked('git add --pathspec-from-file=lists/fifo', self.msg('broad'))
        self.blocked('git add --pathspec-from-file=lists/dot', self.msg('broad'))
        self.blocked('git add --pathspec-from-file=lists/star', self.msg('broad'))
        self.blocked('git add --pathspec-from-file=lists/local', self.msg('local'))
        self.blocked('git ls-files -m | git add --pathspec-from-file=-', self.msg('broad'))
        self.blocked('git add --pathspec-from-file="$LIST"', self.msg('broad'))

    def test_workspace_issue_labels(self):
        ws = 'gh issue create -R phosphorworks/workspace --title T --body B'
        self.blocked(ws, self.msg('issue_labels'))
        self.blocked(ws + ' --label enhancement', self.msg('issue_labels'))
        self.blocked(ws + ' --label "repo: Lambent"', self.msg('issue_labels'))
        self.allowed(ws + ' --label "repo: Lambent" --label enhancement')
        self.allowed(ws + ' -l "repo: Lambent,area: ci" -l bug')
        self.allowed(ws + ' --label="repo: PlasmaZones" --label=decision')
        self.allowed('gh issue create -R phosphorworks/workspace --web')
        self.allowed('gh issue create -R phosphorworks/PlasmaZones --title T --body B')
        self.allowed('gh issue list -R phosphorworks/workspace')
        with tempfile.TemporaryDirectory() as tmp:
            checkout = git_repo(os.path.join(tmp, 'workspace'))
            self.blocked('gh issue create --title T --body B', self.msg('issue_labels'), cwd=checkout)
            self.allowed('gh issue create --title T --body B --label "repo: workspace" --label bug', cwd=checkout)
            other = git_repo(os.path.join(tmp, 'Lambent'))
            self.allowed('gh issue create --title T --body B', cwd=other)

    def test_push(self):
        self.blocked('git push --force origin feat', self.msg('push'))
        self.blocked('git push origin +feat', self.msg('push'))
        self.blocked('git push origin main', self.msg('push_main'))
        self.assertIn('workspace/tools/pr-wait', self.msg('push_main'))
        self.assertNotIn('The user merges it', self.msg('push_main'))
        self.blocked('git push origin HEAD:refs/heads/main', self.msg('push_main'))
        self.blocked('git push --all', self.msg('push_main'))
        self.allowed('git push -u origin chore/claude-tooling')
        self.allowed('git push --force-with-lease origin feat/x')
        self.allowed('git push --force-with-lease=feat/x:abc123 --force-if-includes origin feat/x')
        self.blocked('git push --force-with-lease origin main', self.msg('push_main'))
        self.blocked('git push --force-with-lease --force origin feat/x', self.msg('push'))
        self.blocked('git push --force-with-lease origin +feat/x', self.msg('push'))
        self.allowed('git push')
        with tempfile.TemporaryDirectory() as tmp:
            on_main = git_repo(os.path.join(tmp, 'm'), branch='main')
            self.blocked('git push', self.msg('push_main'), cwd=on_main)
            self.blocked('git push origin HEAD', self.msg('push_main'), cwd=on_main)
            self.blocked('git push origin "$(git branch --show-current)"', self.msg('push_main'), cwd=on_main)
            self.blocked(f'cd {on_main} && git push', self.msg('push_main'))
            self.blocked(f'pushd {on_main}; git push', self.msg('push_main'))
            self.blocked(f'env -C {on_main} git push', self.msg('push_main'))
            self.blocked(f'git -C {on_main} push', self.msg('push_main'))
            self.blocked(f'bash -c "cd {on_main} && git push"', self.msg('push_main'))
            git('-C', on_main, 'checkout', '-q', '-b', 'feat')
            self.allowed('git push', cwd=on_main)
            self.blocked('cd "$SOMEWHERE" && git push', self.msg('push_unknown'), cwd=on_main)
            self.blocked('GIT_DIR=/x/.git git push', self.msg('push_unknown'))
            self.blocked('export GIT_DIR=/x/.git; git push', self.msg('push_unknown'))
            self.allowed('cd "$SOMEWHERE" && git push -u origin feat', cwd=on_main)

    def test_messages_name_no_app(self):
        g = core.Guard(default, self.root)
        for key, text in g.config['messages'].items():
            for app in ('PlasmaZones', 'Afterglow', 'plasmazonesd', 'afterglow'):
                self.assertNotIn(app, text, key)


class Edits(Case):
    def test_build_trees(self):
        g = self.guard()
        for rel in ('build/CMakeCache.txt', 'build-audit/x.cpp', '.cache/cpm/luau/x.h'):
            self.assertIsNotNone(g.edit(os.path.join(self.root, rel)), rel)
        for rel in ('src/main.cpp', 'data/build-inspector.luau', 'Testing/x.log'):
            self.assertIsNone(g.edit(os.path.join(self.root, rel)), rel)
        self.assertIsNone(g.edit('/tmp/build/x'))


class FailClosed(unittest.TestCase):
    def run_guard(self, stdin, project):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=project)
        return subprocess.run([sys.executable, '-I', str(HERE / 'guard.py')], input=stdin, capture_output=True,
                              text=True, env=env, cwd='/')

    def test_malformed(self):
        g = core.Guard(default, '/tmp')
        for call in ([], 'x', {'tool_name': 5}, {'tool_name': 'Bash', 'tool_input': []},
                     {'tool_name': 'Bash', 'tool_input': {'command': 5}},
                     {'tool_name': 'Edit', 'tool_input': {'file_path': ['x']}},
                     {'tool_name': 'Bash', 'tool_input': {'command': 'ls'}, 'cwd': 3}):
            with self.assertRaises(ValueError, msg=repr(call)):
                g.call(call)
        with tempfile.TemporaryDirectory() as tmp:
            for stdin in ('', 'not json', '[]', '{"tool_name":"Bash","tool_input":{"command":5}}'):
                out = self.run_guard(stdin, tmp)
                self.assertEqual(out.returncode, 2, stdin)
                self.assertIn('could not check this call', out.stderr, stdin)

    def test_isolated_end_to_end(self):  # decision 4: runs under python3 -I from any directory
        with tempfile.TemporaryDirectory() as tmp:
            call = {'tool_name': 'Bash', 'tool_input': {'command': 'sudo ls'}, 'cwd': tmp}
            out = self.run_guard(json.dumps(call), tmp)
            self.assertEqual(out.returncode, 2)
            self.assertIn('Do not use sudo', out.stderr)
            call['tool_input']['command'] = 'ls'
            out = self.run_guard(json.dumps(call), tmp)
            self.assertEqual((out.returncode, out.stderr), (0, ''))
            out = self.run_guard(json.dumps({'tool_name': 'Read', 'tool_input': {'file_path': '/x'}}), tmp)
            self.assertEqual(out.returncode, 0)


class Selection(unittest.TestCase):
    def test_repositories(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, module in (('PlasmaZones', plasmazones), ('Afterglow', afterglow), ('Phosphor', phosphor),
                                 ('Lambent', lambent), ('workspace', workspace), ('phosphor-libs', default),
                                 ('Facet', default)):
                path = git_repo(os.path.join(tmp, name))
                self.assertIs(guard.repository_module(guard.repository_name(path)), module, name)
                sub = os.path.join(path, 'src', 'deep')
                os.makedirs(sub)
                self.assertIs(guard.repository_module(guard.repository_name(sub)), module, name)
            # A linked worktree counts as its main checkout
            wt = os.path.join(tmp, 'Afterglow', '.claude', 'worktrees', 'agent-1')
            git('-C', os.path.join(tmp, 'Afterglow'), 'worktree', 'add', '-q', '-b', 'w', wt)
            self.assertEqual(guard.repository_name(wt), 'Afterglow')
            # Not a repository: the directory's own name, case-insensitively
            plain = os.path.join(tmp, 'plain', 'AFTERGLOW')
            os.makedirs(plain)
            self.assertIs(guard.repository_module(guard.repository_name(plain)), afterglow)
            self.assertIs(guard.repository_module('../evil'), default)
            self.assertIs(guard.repository_module('__init__'), default)
            with mock.patch.dict(os.environ, {'CLAUDE_PROJECT_DIR': os.path.join(tmp, 'PlasmaZones')}):
                self.assertIs(guard.guard_for().repo, plasmazones)


class PlasmaZones(Case):
    repo = plasmazones

    def test_install(self):
        for c in ('make post-install', 'run-slot make post-install', 'DESTDIR=/tmp/stage make post-install',
                  'make uninstall'):
            self.blocked(c, self.msg('install'))
        self.assertIn('PlasmaZones', self.msg('install'))
        self.assertNotIn('moon', self.msg('install'))

    def test_kill_messages(self):
        self.blocked('pkill -f plasmazonesd', plasmazones.CONFIG['messages']['pkill'])
        self.blocked('kill $(pgrep -f plasmazonesd)', plasmazones.CONFIG['messages']['pgrep_kill'])

    def test_host_dbus(self):
        M = plasmazones.MSG_HOST_DBUS
        self.blocked('qdbus6 org.phosphor_works.Placement /org/phosphor_works/Placement', M)
        self.assertIn('plasmazones:verify-live', M)
        self.blocked('busctl --user call org.phosphor_works.Placement /X a b', M)
        self.blocked('dbus-send --session --dest=org.phosphor_works.Placement /X a.b', M)
        self.blocked('bash -c "qdbus6 org.phosphor_works.Placement"', M)
        self.allowed('. "$XDG_RUNTIME_DIR/pz-nested/env.sh"; qdbus6 org.phosphor_works.Placement '
                     '/org/phosphor_works/Placement')
        self.allowed('bash -c \'. "$XDG_RUNTIME_DIR/pz-nested/env.sh" && qdbus6 org.phosphor_works.Placement\'')
        self.allowed('. "$XDG_RUNTIME_DIR/pz-nested/env.sh"; bash -c "qdbus6 org.phosphor_works.Placement"')
        self.allowed('export DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/b; qdbus6 org.phosphor_works.Placement')
        self.allowed('DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/dbus-x qdbus6 org.phosphor_works.Placement')
        self.allowed('DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/x bash -c "qdbus6 org.phosphor_works.Placement"')
        self.allowed('dbus-run-session -- qdbus6 org.phosphor_works.Placement')
        self.allowed('gdbus call --address unix:path=/tmp/b --dest org.phosphor_works.Placement -o /X -m a.b')
        self.blocked('gdbus call --session --dest org.phosphor_works.Facet -o /org/phosphor_works/Facet -m a.b', M)
        self.allowed('qdbus6 org.kde.KWin /KWin supportInformation')
        self.allowed('grep -rn org.phosphor_works plasmazones/data/dbus')

    def test_desktop(self):
        M = plasmazones.MSG_DESKTOP
        self.blocked('kwin_wayland --replace &', M)
        self.blocked('plasmashell --replace', M)
        self.blocked('kquitapp6 plasmashell', M)
        self.blocked('systemctl --user restart plasmazones.service', M)
        self.blocked('systemctl --user stop plasma-kwin_wayland.service', M)
        self.allowed('systemctl --user status plasmazones.service')
        self.allowed('journalctl --user -u plasma-kwin_wayland.service -n 50')
        self.allowed('tools/nested-kwin/run-nested.sh 2 1600 900')
        self.allowed('dbus-run-session -- bash -c "kwin_wayland --replace"')

    def test_local_paths(self):
        self.blocked('git add .claude/audit-state.json', self.msg('local'))
        self.blocked('git add Testing/Temporary/LastTest.log', self.msg('local'))
        self.blocked('git add scratchpad/notes.txt', self.msg('local'))
        self.allowed('git add data/build-inspector.luau')

    def test_build_trees(self):
        g = self.guard()
        for rel in ('build/CMakeCache.txt', 'build-audit/x.cpp', '.cache/cpm/luau/x.h', 'Testing/x.log',
                    '.claude/worktrees/pr1165/build/x.cpp'):
            self.assertIsNotNone(g.edit(os.path.join(self.root, rel)), rel)
        for rel in ('plasmazones/src/daemon.cpp', '.claude/hooks/guard.py',
                    'cmake/PlasmaZonesDependencies.cmake', '.claude/worktrees/pr1165/plasmazones/src/x.cpp'):
            self.assertIsNone(g.edit(os.path.join(self.root, rel)), rel)
        self.assertIsNone(g.edit('/tmp/build/x'))

    def test_phosphor_and_lambent_session_protection(self):
        with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': RUN}, clear=True):
            self.blocked('systemctl --user stop phosphor.service', phosphor.MSG_SESSION_UNIT)
            self.blocked('phosphorctl windows list', phosphor.MSG_HOST_IPC)
            self.blocked('lambentctl bar list', phosphor.MSG_HOST_IPC)
            self.allowed('PHOSPHOR_SOCKET=/tmp/nested/phosphor.sock phosphorctl windows list')


# The user's session as the Afterglow rules see it: a pane of the user's Afterglow on wayland-0
SESSION = {'XDG_RUNTIME_DIR': RUN, 'WAYLAND_DISPLAY': 'wayland-0',
           'AFTERGLOW_SOCKET': f'{RUN}/afterglow-wayland-0.sock',
           'AFTERGLOW_PANE_ID': '3', 'HOME': os.path.expanduser('~')}


class Afterglow(Case):
    repo = afterglow

    def setUp(self):
        patcher = mock.patch.dict(os.environ, SESSION)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop('XDG_STATE_HOME', None)

    def test_ctl(self):
        self.blocked('afterglow ctl list-panes', afterglow.MSG_CTL)
        self.blocked('afterglow ctl close --pane 9', afterglow.MSG_CTL)
        self.blocked('afterglow ctl set-user-var --pane 9 agent_progress=1/2', afterglow.MSG_CTL)
        self.blocked('afterglow ctl set-user-var --pane=9 agent_progress=1/2', afterglow.MSG_CTL)
        self.blocked('AFTERGLOW_PANE_ID=9 afterglow ctl set-user-var agent_progress=1/2', afterglow.MSG_CTL)
        self.blocked('afterglow ctl set-user-var agent_progress=1/2 && afterglow ctl close', afterglow.MSG_CTL)
        self.blocked('aglow run build', afterglow.MSG_CTL)
        self.blocked('aglow run agent-fleet spawn-worker task', afterglow.MSG_CTL)
        self.blocked('aglow run agent-fleet attach work', afterglow.MSG_CTL)
        self.blocked('aglow run agent-fleet toggle-sidebar', afterglow.MSG_CTL)
        self.blocked('aglow run --pane 9 agent-fleet report working', afterglow.MSG_CTL)
        self.blocked('WAYLAND_DISPLAY=wayland-9 afterglow ctl list-panes', afterglow.MSG_CTL)  # pane socket wins
        self.allowed('AFTERGLOW_SOCKET=/tmp/t/test.sock AFTERGLOW_PANE_ID= afterglow ctl list-panes')
        self.allowed('env -u AFTERGLOW_SOCKET -u AFTERGLOW_PANE_ID WAYLAND_DISPLAY=wayland-9 afterglow ctl x')
        self.allowed('afterglow ctl --help')
        self.allowed('afterglow ctl set-user-var agent_progress=2/5 agent_pr=#12')
        self.allowed('aglow run agent-fleet report working "Running tests"')
        self.allowed('aglow run agent-fleet subagent start s1 "Agent" "Task"')
        self.allowed('aglow run agent-fleet render-preview /tmp/preview.png')
        self.allowed('afterglow run agent-fleet report done "Finished"')
        self.allowed('afterglow ctl list-panes', tool=afterglow.MCP_RUN)  # the agent session's own pane

    def test_mux(self):
        for c in ('afterglow mux ls', 'aglow-mux', 'afterglow-mux', 'afterglow ctl --session s list',
                  'afterglow --mux-attach work', 'XDG_RUNTIME_DIR=/tmp/r afterglow mux ls',
                  'XDG_RUNTIME_DIR=/tmp/r XDG_STATE_HOME=/tmp/s afterglow mcp',
                  'systemctl --user restart aglow-mux', 'systemctl --user stop afterglow-mux.service',
                  'systemctl --user kill app.slice', f'rm -rf {RUN}/aglow-mux', f'rm {RUN}/aglow-mux/x.sock',
                  'rm -rf "$XDG_RUNTIME_DIR/aglow-mux"', 'rm -rf ~/.local/state'):
            self.blocked(c, afterglow.MSG_MUX)
        for c in ('afterglow mux', 'afterglow mux --help', 'afterglow mcp --help', 'aglow-mux --version',
                  'XDG_RUNTIME_DIR=/tmp/r XDG_STATE_HOME=/tmp/s afterglow mux ls',
                  'XDG_RUNTIME_DIR=/tmp/r XDG_STATE_HOME=/tmp/s bash -c "afterglow mux ls"',
                  'XDG_RUNTIME_DIR=/tmp/r XDG_STATE_HOME=/tmp/s XDG_CONFIG_HOME=/tmp/c HOME=/tmp/h afterglow mcp',
                  'systemctl --user status aglow-mux', 'rm -rf build/mux'):
            self.allowed(c)

    def test_mcp_build(self):
        self.blocked('claude mcp add afterglow build/afterglow/afterglow mcp', afterglow.MSG_MCP_BUILD)
        self.blocked('claude mcp add ag /src/build-asan/afterglow/afterglow mcp', afterglow.MSG_MCP_BUILD)
        self.allowed('claude mcp add afterglow /usr/bin/afterglow mcp')

    def test_launch(self):
        self.assertIn('afterglow:verify-live', afterglow.MSG_LAUNCH)
        for c in ('afterglow', './build/afterglow/afterglow -e htop', 'valgrind build/afterglow/afterglow',
                  'gdb --args build/afterglow/afterglow', 'heaptrack afterglow --title x'):
            self.blocked(c, afterglow.MSG_LAUNCH)
        for c in ('afterglow --version', 'afterglow --help', 'afterglow --config-reference',
                  'WAYLAND_DISPLAY=wayland-9 afterglow', 'XDG_RUNTIME_DIR=/tmp/nested afterglow',
                  'gdb -batch -ex run build/afterglow/afterglow'):
            self.allowed(c)

    def test_messages(self):
        self.blocked('pkill afterglow', afterglow.CONFIG['messages']['pkill'])
        self.blocked('kill $(pgrep afterglow)', afterglow.CONFIG['messages']['pgrep_kill'])
        self.blocked('cmake --install build', afterglow.CONFIG['messages']['install'])

    def test_build_inspector(self):
        self.allowed('git add examples/scripts/build-inspector.luau')
        self.allowed('git add build-inspector.luau')
        self.blocked('git add build/afterglow/x', self.msg('local'))
        self.assertIsNone(self.guard().edit(os.path.join(self.root, 'build-inspector.luau')))

    def test_mcp_tool_call(self):
        g = self.guard()
        call = {'tool_name': afterglow.MCP_RUN, 'tool_input': {'command': 'sudo make'}}
        self.assertEqual(g.call(call), g.message('sudo'))
        call['tool_input']['command'] = 'afterglow mux ls'
        self.assertEqual(g.call(call), afterglow.MSG_MUX)
        call['tool_input']['command'] = 'afterglow ctl list-panes'
        self.assertIsNone(g.call(call))
        self.assertIsNone(core.Guard(default, self.root).call(call))  # not a shell tool of other repositories


class AfterglowFiles(unittest.TestCase):
    """Generated files and the sibling repositories, in a tree like phosphor-works/."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = self.tmp.name
        self.app = git_repo(os.path.join(base, 'Afterglow'))
        self.libs = git_repo(os.path.join(base, 'phosphor-libs'))
        self.pz = git_repo(os.path.join(base, 'PlasmaZones'))
        self.other = git_repo(os.path.join(base, 'Lambent'))
        self.wt = os.path.join(self.app, '.claude', 'worktrees', 'a')
        git('-C', self.app, 'worktree', 'add', '-q', '-b', 'w', self.wt)

    def test_generated(self):
        g = core.Guard(afterglow, self.app)
        msg = g.edit(os.path.join(self.app, 'docs/CONFIGURATION.md'))
        self.assertIn('generate-reference.py', msg)
        unicode_tables = os.path.join(self.app, 'libs/afterglow-vt/src/UnicodeTables.inc')
        self.assertIn('gen_unicode_tables.py', g.edit(unicode_tables))
        self.assertIsNone(g.edit(os.path.join(self.app, 'docs/MUX.md')))
        self.assertIsNotNone(g.edit(os.path.join(self.app, 'build/x.cpp')))

    def test_siblings(self):
        for project in (self.app, self.wt):  # a worktree's siblings are those of its main checkout
            g = core.Guard(afterglow, project)
            msg = g.edit(os.path.join(self.libs, 'src/x.cpp'))
            self.assertIsNotNone(msg)
            self.assertIn('phosphor-libs', msg)
            self.assertIsNotNone(g.edit(os.path.join(self.pz, 'CMakeLists.txt')))
            self.assertIsNone(g.edit(os.path.join(self.other, 'x')))
            self.assertIsNotNone(g.bash(f'git -C {self.libs} commit -m x', project))
            self.assertIsNotNone(g.bash(f'cd {self.pz} && git add src/x.cpp', project))
            self.assertIsNone(g.bash(f'git -C {self.libs} log', project))
            self.assertIsNone(g.bash(f'git -C {self.other} add x', project))
        # Other repositories protect no siblings
        for repo in (workspace, plasmazones, default):
            self.assertIsNone(core.Guard(repo, self.app).edit(os.path.join(self.libs, 'src/x.cpp')), repo)


class SharedMainCheckouts(unittest.TestCase):
    """The main checkout of a suite repository stays on main: work happens in worktrees."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = self.tmp.name
        os.makedirs(os.path.join(base, 'workspace'))
        git_repo(os.path.join(base, 'workspace'), branch='main')
        open(os.path.join(base, 'workspace', 'workspace.repos'), 'w').close()
        self.app = git_repo(os.path.join(base, 'Lambent'), branch='main')
        self.wt = os.path.join(base, '.worktrees', 'set', 'Lambent')
        git('-C', self.app, 'worktree', 'add', '-q', '-b', 'set', self.wt)
        self.claude_wt = os.path.join(self.app, '.claude', 'worktrees', 'a')
        git('-C', self.app, 'worktree', 'add', '-q', '-b', 'a', self.claude_wt)
        self.outside = git_repo(os.path.join(base, 'elsewhere', 'Thing'), branch='main')
        self.new = os.path.join(base, 'Fresh')
        os.makedirs(self.new)
        git('init', '-q', '-b', 'main', self.new)
        self.g = core.Guard(default, self.app)
        self.msg = self.g.message('main_checkout', name='Lambent', top=os.path.realpath(self.app))

    def test_git_in_the_main_checkout(self):
        for c in ('git commit -m x', 'git add a.txt', 'git switch -c feat', 'git checkout -b feat', 'git stash',
                  'git rebase origin/main', 'git reset --hard', 'git restore a.txt', 'git checkout feat'):
            self.assertEqual(self.g.bash(c, self.app), self.msg, c)
        self.assertEqual(self.g.bash(f'git -C {self.app} commit -m x', self.wt), self.msg)
        for c in ('git status', 'git log', 'git fetch', 'git pull --ff-only', 'git switch main', 'git checkout main',
                  'git worktree add ../.worktrees/x/Lambent -b x origin/main', 'git push -u origin set'):
            self.assertIsNone(self.g.bash(c, self.app), c)

    def test_git_in_worktrees(self):
        for where in (self.wt, self.claude_wt):
            for c in ('git commit -m x', 'git add a.txt', 'git rebase origin/main'):
                self.assertIsNone(self.g.bash(c, where), (c, where))

    def test_edits(self):
        self.assertEqual(self.g.edit(os.path.join(self.app, 'src', 'new.cpp')), self.msg)
        self.assertIsNone(self.g.edit(os.path.join(self.wt, 'src', 'new.cpp')))
        self.assertIsNone(self.g.edit(os.path.join(self.claude_wt, 'x.md')))
        self.assertIsNone(self.g.edit(os.path.join(self.outside, 'x.md')))  # not beside workspace/

    def test_cd_chains(self):
        """Only `cd DIR && ...` moves the check. Every other cd keeps the directories before it."""
        base = os.path.dirname(self.app)
        scratch = os.path.join(base, 'scratch')
        os.makedirs(scratch)
        os.makedirs(os.path.join(self.app, 'src'))
        home = os.path.join(base, 'private', 'home')
        app, wt = self.app, self.wt
        hinted = self.msg + ' ' + self.g.message('uncertain_cd')
        # The media capture seeded a git repository under a private HOME from a session in the main checkout
        seed = (f'H={home}; mkdir -p $H/Projects/aurora; cd $H/Projects/aurora && git init -q -b main . &&\n'
                '  git config user.name Demo && git add README.md && git commit -q -m "chore: x"')
        for allowed in (seed,
                        f'cd {wt} && git commit -m x',
                        f'cd {wt} >/dev/null 2>&1 && git add a.txt && git commit -m x',
                        f'cd {wt} &>/dev/null && git commit -m x',
                        f'git status; cd {wt} && git commit -m x | cat',
                        f'W={wt}; cd "$W" && git add a.txt',
                        f'W={wt}; export W; cd "$W" && git add a.txt',
                        f'W={wt}\ncd "${{W}}" && git add a.txt',
                        f'git init -q {scratch}/new; cd {scratch}/new && git commit -m x',
                        f'cd {wt} || exit 1; git commit -m x',
                        f'cd {wt} || exit; git add a.txt\ngit commit -m x',
                        f'cd {wt} && git status --short | head -5 && git commit -m x',
                        f'cd {wt} && workspace/tools/run-slot make 2>&1 | tail -3 && git add a.txt && git commit -m x',
                        f'cd {wt} && git diff --stat |& tail -1 && git commit -m x',
                        f'H={scratch}; git -C $H/repo commit -m x'):
            self.assertIsNone(self.g.bash(allowed, app), allowed)
        # The main checkout stays protected: written out, through a variable, and in every unclear case
        for where in (wt, scratch):
            self.assertEqual(self.g.bash(f'cd {app} && git commit -m x', where), self.msg)
            self.assertEqual(self.g.bash(f'R={app}; cd $R && git commit -m x', where), self.msg)
            self.assertEqual(self.g.bash(f'export R={app}; cd "${{R}}/src"; git add a.txt', where), hinted)
            self.assertEqual(self.g.bash(f'R={app}; git -C $R commit -m x', where), self.msg)
        unclear = (
            'cd "$ELSEWHERE" && git commit -m x', 'H=$(mktemp -d); cd $H; git commit -m x',
            f'(cd {scratch} && git commit -m x)', f'cd {base}/missing; git commit -m x', 'cd -; git add a',
            f'(cd {scratch}); git commit -m x', f'cd {scratch}; git commit -m x', f'cd {scratch}\ngit commit -m x',
            f'mkdir -p {scratch}/b && cd {scratch}/b && git commit -m x',
            # going back to the start
            f'pushd {wt}; git status; popd; git commit -m x',
            f'pushd {wt} >/dev/null && git status && popd && git add a.txt',
            f'cd {wt} && git status; cd - && git commit -m x',
            f'cd {wt} && git status && cd - && git commit -m x',
            f'cd {wt} && cd $OLDPWD && git commit -m x',
            f'cd {wt}; cd "${{OLDPWD}}"; git commit -m x',
            f'pushd {wt}; pushd; git commit -m x',
            f'cd {wt} && pushd && git commit -m x',
            # a cd that may not run, or that runs in a subshell
            f'cd {wt} || cd {scratch}; git commit -m x',
            f'cd {scratch} || true; git commit -m x',
            f'cd {wt} | true; git commit -m x',
            f'cd {wt} & git commit -m x',
            f'cd {wt} && git status & git commit -m x',
            f'false && cd {wt}; git commit -m x',
            f'[ -d {wt} ] && cd {wt}\ngit commit -m x',
            f'true && cd {wt} && git commit -m x',
            f'if true; then cd {wt}; fi; git commit -m x',
            f'if true; then cd {wt} && git commit -m x; fi',
            f'while false; do cd {wt}; done; git commit -m x',
            f'case x in y) cd {wt};; esac; git commit -m x',
            f'{{ cd {wt}; }}; git commit -m x',
            f'f() {{ cd {wt}; }}; f && git commit -m x',
            f'cd {wt} && git status; git commit -m x',
            # a glob or the directory stack is the shell's to decide
            f'cd {base}/Lam* && git commit -m x', f'cd {base}/Lamb?nt && git commit -m x',
            f'pushd {wt}; cd -0 && git commit -m x', f'pushd {wt}; cd +1 && git commit -m x',
            f'pushd {wt}; cd -1 && git commit -m x',
            # a top-level return does not stop a bash script
            f'cd {wt} || return; git commit -m x', f'bash -c "cd {base}/nope || return; git commit -m x"',
            # source, . and eval run in this shell, and may cd
            f'cd {wt} && source x.sh && git commit -m x', f'cd {wt} && . ./x.sh && git commit -m x',
            f'cd {wt} && eval "$X" && git commit -m x',
            f'cd {wt} && git status | cd {app} && git commit -m x',
            f'cd {wt} || exit 1 | true; git commit -m x',
            f'cd {wt} && env -C {app} true && git commit -m x',
            # child shells start from every directory: they inherit OLDPWD
            f'cd {wt} && bash -c "cd - && git commit -m x"',
            f'cd {wt} && bash -c "git commit -m x"',
            # an assignment that may not run, or that runs in a subshell, makes the variable unknown
            f'R={app}; false && R={wt}; cd $R && git commit -m x',
            f'R={app}; true || R={wt}; cd $R && git commit -m x',
            f'R={app}; (R={wt}); cd $R && git commit -m x',
            f'R={app}; if true; then R={wt}; fi; cd $R && git commit -m x',
            f'R={wt}; read R < /dev/null; cd $R && git commit -m x',
            f'R={wt}; unset R; cd $R && git commit -m x',
            f'R={wt}; R+=/../../../Lambent; cd $R && git commit -m x',
            f'R={wt}; declare R+=/../../../Lambent; cd $R && git commit -m x',
            f'R={wt}; export R+=/../../../Lambent; cd $R && git commit -m x',
            f'readonly R={app}; R={wt}; cd $R && git commit -m x',
            f'declare -r R={app}; R={wt}; cd $R && git commit -m x',
            f'X={app}; declare -n R=X; cd $R && git commit -m x',
            f'R=; : ${{R:={app}}}; cd $R && git commit -m x',
            f'R={wt}; let R=1; cd $R && git commit -m x',
            f'cd {wt}/{{..,x}}/../../Lambent && git commit -m x',
        )
        for command in unclear:
            self.assertEqual(self.g.bash(command, app), hinted, command)
        # A chain that moves to the main checkout is refused there
        self.assertEqual(self.g.bash(f'cd {app} || exit 1; git add a.txt', wt), self.msg)
        # A glob that matches the main checkout is the main checkout, for cd and for git -C
        self.assertEqual(self.g.bash(f'cd {base}/Lamb?nt && git commit -m x', wt), hinted)
        self.assertEqual(self.g.bash(f'git -C {base}/Lam*nt commit -m x', wt), self.msg)

    def test_a_new_repository_takes_its_first_commit(self):
        self.assertIsNone(self.g.bash('git commit -m "feat: create Fresh"', self.new))


class PhosphorAndLambent(Case):
    repo = phosphor

    def setUp(self):
        env = {
            'XDG_RUNTIME_DIR': RUN,
            'WAYLAND_DISPLAY': 'wayland-0',
            'PHOSPHOR_SOCKET': f'{RUN}/phosphor-wayland-0.sock',
            'LAMBENT_SOCKET': f'{RUN}/lambent.sock',
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_systemctl_session_units(self):
        M = phosphor.MSG_SESSION_UNIT
        for c in ('systemctl --user restart phosphor-session.target',
                  'systemctl --user stop phosphor-session.target',
                  'systemctl --user start phosphor-session.target',
                  'systemctl --user restart phosphor.service',
                  'systemctl --user stop phosphor.service',
                  'systemctl --user start phosphor.service',
                  'systemctl --user stop phosphor',
                  'systemctl --user restart lambent.service',
                  'systemctl --user stop lambent.service',
                  'systemctl --user start lambent.service',
                  'systemctl --user kill lambent',
                  'systemctl --user mask phosphor-session.target'):
            self.blocked(c, M)
        for c in ('systemctl --user status phosphor-session.target',
                  'systemctl --user status phosphor.service',
                  'systemctl --user status lambent.service',
                  'systemctl --user is-active phosphor.service',
                  'journalctl --user -u phosphor.service -n 50',
                  'systemctl --user restart unrelated.service'):
            self.allowed(c)

    def test_pkill_and_killall(self):
        for c in ('pkill phosphor', 'pkill -f lambent', 'killall phosphor', 'killall lambent'):
            self.blocked(c, phosphor.CONFIG['messages']['pkill'])
        for c in ('kill $(pgrep phosphor)', 'kill $(pgrep -f lambent)'):
            self.blocked(c, phosphor.CONFIG['messages']['pgrep_kill'])

    def test_host_ipc_blocked_and_nested_allowed(self):
        M = phosphor.MSG_HOST_IPC
        for c in ('phosphorctl windows list',
                  'lambentctl bar list',
                  './build/src/ctl/phosphorctl session quit',
                  './build/lambent/cli/lambentctl/lambentctl shell quit',
                  'bash -c "phosphorctl windows list"',
                  'bash -c "lambentctl bar list"',
                  f'PHOSPHOR_SOCKET={RUN}/phosphor-wayland-0.sock phosphorctl windows list',
                  f'LAMBENT_SOCKET={RUN}/lambent.sock lambentctl bar list',
                  f'phosphorctl --socket {RUN}/phosphor-wayland-0.sock windows list',
                  f'lambentctl --socket={RUN}/lambent.sock bar list',
                  'XDG_RUNTIME_DIR=/tmp/nested phosphorctl windows list',
                  'XDG_RUNTIME_DIR=/tmp/nested lambentctl bar list',
                  'PHOSPHOR_SOCKET=/tmp/nested/phosphor.sock; phosphorctl windows list',
                  'PHOSPHOR_SOCKET="$SOCK" phosphorctl windows list'):
            self.blocked(c, M)
        for c in ('tools/nested-phosphor ctl phosphor windows list',
                  'workspace/tools/nested-phosphor ctl lambent bar list',
                  'PHOSPHOR_SOCKET=/tmp/nested/phosphor.sock phosphorctl windows list',
                  'LAMBENT_SOCKET=/tmp/nested/lambent.sock lambentctl bar list',
                  f'PHOSPHOR_SOCKET={RUN}/phosphor-nested-a/runtime/phosphor.sock phosphorctl windows list',
                  f'LAMBENT_SOCKET={RUN}/lambent-nested/runtime/lambent.sock lambentctl bar list',
                  'export PHOSPHOR_SOCKET=/tmp/nested/phosphor.sock; phosphorctl windows list',
                  'export LAMBENT_SOCKET=/tmp/nested/lambent.sock; lambentctl bar list',
                  'env -u PHOSPHOR_SOCKET XDG_RUNTIME_DIR=/tmp/nested phosphorctl windows list',
                  'PHOSPHOR_SOCKET= XDG_RUNTIME_DIR=/tmp/nested phosphorctl windows list',
                  'LAMBENT_SOCKET= XDG_RUNTIME_DIR=/tmp/nested lambentctl bar list',
                  'phosphorctl --socket /tmp/nested/phosphor.sock windows list',
                  'phosphorctl --socket=/tmp/nested/phosphor.sock windows list',
                  'phosphorctl -s /tmp/nested/phosphor.sock windows list',
                  'lambentctl --socket /tmp/nested/lambent.sock bar list',
                  '. "$XDG_RUNTIME_DIR/phosphor-nested-default/env.sh"; phosphorctl windows list',
                  'source "$XDG_RUNTIME_DIR/lambent-nested/env.sh" && lambentctl bar list',
                  'PHOSPHOR_SOCKET=/tmp/nested/p.sock bash -c "phosphorctl windows list"',
                  'phosphorctl', 'phosphorctl --help', 'phosphorctl -h', 'phosphorctl --version', 'phosphorctl help',
                  'lambentctl', 'lambentctl --help', 'lambentctl --version', 'lambentctl help'):
            self.allowed(c)

    def test_host_ipc_blocked_when_socket_env_unset(self):
        with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': RUN}, clear=True):
            self.blocked('phosphorctl windows list', phosphor.MSG_HOST_IPC)
            self.blocked('lambentctl bar list', phosphor.MSG_HOST_IPC)
            self.allowed('XDG_RUNTIME_DIR=/tmp/nested phosphorctl windows list')
            self.allowed('XDG_RUNTIME_DIR=/tmp/nested lambentctl bar list')

    def test_nested_subshell_exports_do_not_mutate_outer_scope(self):
        M = phosphor.MSG_HOST_IPC
        self.blocked('bash -c "export PHOSPHOR_SOCKET=/tmp/nested/p.sock && phosphorctl windows list"; '
                     'phosphorctl windows list', M)
        self.blocked(f'export PHOSPHOR_SOCKET={RUN}/phosphor-wayland-0.sock; '
                     'bash -c "export PHOSPHOR_SOCKET=/tmp/nested/p.sock && phosphorctl windows list"; '
                     'phosphorctl windows list', M)
        self.allowed('export PHOSPHOR_SOCKET=/tmp/nested/p.sock; '
                     'bash -c "unset PHOSPHOR_SOCKET"; '
                     'phosphorctl windows list')


class Lambent(Case):
    repo = lambent

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': RUN, 'LAMBENT_SOCKET': f'{RUN}/lambent.sock'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_lambent_rules(self):
        self.blocked('systemctl --user restart lambent.service', phosphor.MSG_SESSION_UNIT)
        self.blocked('systemctl --user stop phosphor-session.target', phosphor.MSG_SESSION_UNIT)
        self.blocked('lambentctl bar list', phosphor.MSG_HOST_IPC)
        self.blocked('phosphorctl windows list', phosphor.MSG_HOST_IPC)
        self.blocked('pkill lambent', lambent.CONFIG['messages']['pkill'])
        self.allowed('LAMBENT_SOCKET=/tmp/nested/lambent.sock lambentctl bar list')
        self.allowed('tools/nested-phosphor ctl lambent bar list')


class Workspace(Case):
    repo = workspace

    def setUp(self):
        patcher = mock.patch.dict(os.environ, SESSION)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_union(self):
        self.blocked('qdbus6 org.phosphor_works.Placement /X', plasmazones.MSG_HOST_DBUS)
        self.blocked('kwin_wayland --replace', plasmazones.MSG_DESKTOP)
        self.blocked('systemctl --user restart phosphor-session.target', phosphor.MSG_SESSION_UNIT)
        self.blocked('systemctl --user stop lambent.service', phosphor.MSG_SESSION_UNIT)
        self.blocked('phosphorctl windows list', phosphor.MSG_HOST_IPC)
        self.blocked('lambentctl bar list', phosphor.MSG_HOST_IPC)
        self.allowed('tools/nested-phosphor ctl phosphor windows list')
        self.allowed('PHOSPHOR_SOCKET=/tmp/nested/phosphor.sock phosphorctl windows list')
        self.blocked('make post-install', self.msg('install'))
        self.blocked('afterglow ctl list-panes', afterglow.MSG_CTL)
        self.allowed('aglow run agent-fleet report working "Checking workspace"')
        self.allowed('afterglow ctl set-user-var agent_progress=1/3')
        self.blocked('afterglow mux ls', afterglow.MSG_MUX)
        self.blocked('afterglow', afterglow.MSG_LAUNCH)
        self.allowed('afterglow ctl list-panes', tool=afterglow.MCP_RUN)
        self.blocked('cmake --workflow --preset dev', self.msg('run_slot'))
        self.allowed('workspace/tools/run-slot cmake --workflow --preset dev')
        self.assertIsNone(self.guard().edit(os.path.join(os.path.dirname(self.root), 'PlasmaZones', 'x.cpp')))


if __name__ == '__main__':
    unittest.main()
