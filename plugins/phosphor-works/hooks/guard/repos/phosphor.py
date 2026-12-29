# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Phosphor (CLAUDE.md, workspace/tools/nested-phosphor).

The user may run Phosphor and Lambent as their live desktop session. The host-session rules block commands that
restart or stop the user's Phosphor or Lambent systemd units. They also block phosphorctl and lambentctl commands
that target the live IPC sockets. Test in a nested Phosphor session (workspace/tools/nested-phosphor).
"""

import os
import re

SYSTEMCTL_DISRUPT = {
    'start', 'stop', 'restart', 'try-restart', 'reload', 'reload-or-restart', 'try-reload-or-restart',
    'condrestart', 'force-reload', 'kill', 'disable', 'mask', 'isolate', 'freeze',
}
SESSION_UNIT = re.compile(r'^(?:phosphor(?:-session)?|lambent)(?:\.(?:service|target))?$', re.I)

IPC_TOOLS = {
    'phosphorctl': 'PHOSPHOR_SOCKET',
    'lambentctl': 'LAMBENT_SOCKET',
}
IPC_NO_CONNECT = {'-h', '--help', '-v', '--version'}
TRACKED_VARS = ('PHOSPHOR_SOCKET', 'LAMBENT_SOCKET', 'XDG_RUNTIME_DIR')

MSG_SESSION_UNIT = (
    "This command starts, stops or restarts the user's live Phosphor or Lambent desktop session unit "
    '(phosphor-session.target, phosphor.service or lambent.service). Never touch the live desktop session. Use '
    'workspace/tools/nested-phosphor, or ask the user to run it with `! <command>`.'
)
MSG_HOST_IPC = (
    "This command runs `phosphorctl` or `lambentctl` against the user's live desktop session socket. "
    'Target a nested session with `workspace/tools/nested-phosphor ctl phosphor|lambent ...`. '
    "You can also source the nested session's env.sh or pass an isolated socket "
    '(PHOSPHOR_SOCKET=/tmp/..., LAMBENT_SOCKET=/tmp/..., or --socket /tmp/...).'
)

CONFIG = {
    'messages': {
        'pkill': (
            'pkill and killall match by name, and the user may run Phosphor and Lambent on this desktop. '
            "`pkill phosphor` or `pkill lambent` stops the user's live session, and the pattern can match the shell "
            'itself. List processes with `pgrep -a NAME`, run `kill PID` on a nested process, or run '
            '`workspace/tools/nested-phosphor stop`.'
        ),
        'pgrep_kill': (
            "kill with PIDs from pgrep or pidof can match the user's live phosphor or lambent session. "
            'pgrep -f also matches the shell that runs the command because its command line holds the pattern. '
            'List the processes with `pgrep -a NAME`. Then run `kill PID` with the numbers in a separate command.'
        ),
        'install': (
            'Never install or uninstall the build (cmake --install, the install or uninstall target, '
            'cmake_install.cmake). The user installs Phosphor. Only an install into a temporary directory '
            '(--prefix /tmp/... or DESTDIR=/tmp/... on the command itself) is allowed.'
        ),
    },
}


def nested_session_source(word, args):
    """Whether this command sources a nested session's env.sh."""
    return word in ('.', 'source') and bool(args) and os.path.basename(args[0]) == 'env.sh'


def host_runtime_dirs():
    """The host session's runtime root directories (/run/user/UID and $XDG_RUNTIME_DIR)."""
    dirs = {os.path.realpath('/run/user/%d' % os.getuid())}
    runtime = os.environ.get('XDG_RUNTIME_DIR', '')
    if runtime.startswith('/'):
        dirs.add(os.path.realpath(runtime))
    return dirs


def isolated_socket_path(path, env_var):
    """Whether PATH is a literal absolute socket path outside the host session's runtime root."""
    if not path or not isinstance(path, str) or not path.startswith('/'):
        return False
    if any(mark in path for mark in '$`*?[~'):
        return False
    target = os.path.realpath(path)
    host_socket = os.environ.get(env_var)
    if host_socket and target == os.path.realpath(host_socket):
        return False
    return os.path.dirname(target) not in host_runtime_dirs()


def isolated_runtime_dir(path):
    """Whether PATH is a literal absolute XDG_RUNTIME_DIR outside the host session's runtime root."""
    if not path or not isinstance(path, str) or not path.startswith('/'):
        return False
    if any(mark in path for mark in '$`*?[~'):
        return False
    return os.path.realpath(path) not in host_runtime_dirs()


def socket_option(args):
    """The value of --socket or -s in ARGS before --, or None."""
    k = 0
    while k < len(args):
        a = args[k]
        if a == '--':
            break
        if a in ('--socket', '-s') and k + 1 < len(args):
            return args[k + 1]
        if a.startswith('--socket='):
            return a.split('=', 1)[1]
        if a.startswith('-s') and len(a) > 2:
            return a[2:]
        k += 1
    return None


def connects_ipc(args):
    """Whether phosphorctl or lambentctl ARGS connects to an IPC socket."""
    if not args or args == ['help']:
        return False
    return args[0] not in IPC_NO_CONNECT


def effective_env(cmd, scope):
    """The environment visible to CMD, combining os.environ, tracked exports in SCOPE, and cmd.env."""
    env = dict(os.environ)
    for name, value in scope.state.get('phosphor_exports', {}).items():
        if value == '':
            env.pop(name, None)
        else:
            env[name] = value
    for change in cmd.env:
        if change[0] == 'clear':
            env.clear()
        elif change[0] == 'unset':
            env.pop(change[1], None)
        else:
            env[change[1]] = None if any(mark in change[2] for mark in '$`*?[~') else change[2]
    return env


def isolated_ipc(cmd, scope, env_var):
    """Whether phosphorctl or lambentctl reaches a nested session socket instead of the user's live session."""
    if scope.state.get('phosphor_nested'):
        return True
    opt = socket_option(cmd.args)
    if opt is not None:
        return isolated_socket_path(opt, env_var)
    env = effective_env(cmd, scope)
    if env_var in env:
        sock = env[env_var]
        if sock is None:
            return False
        if sock:
            return isolated_socket_path(sock, env_var)
    runtime = env.get('XDG_RUNTIME_DIR')
    return isolated_runtime_dir(runtime)


def disrupts_session_unit(word, args):
    """Whether systemctl --user starts, stops, restarts or masks Phosphor or Lambent units."""
    if word != 'systemctl' or '--user' not in args:
        return False
    operands = [a for a in args if not a.startswith('-')]
    return bool(operands and operands[0] in SYSTEMCTL_DISRUPT
                and any(SESSION_UNIT.fullmatch(u) for u in operands[1:]))


def check(cmd, guard, scope):
    word, args = cmd.word, cmd.args
    if nested_session_source(word, args):
        scope.state['phosphor_nested'] = True
    elif word == 'export':
        exports = dict(scope.state.get('phosphor_exports', {}))
        for a in args:
            for var in TRACKED_VARS:
                if a.startswith(var + '='):
                    val = a.split('=', 1)[1]
                    exports[var] = None if any(m in val for m in '$`*?[~') else val
        scope.state['phosphor_exports'] = exports
    elif word == 'unset':
        exports = dict(scope.state.get('phosphor_exports', {}))
        for a in args:
            if a in TRACKED_VARS:
                exports[a] = ''
        scope.state['phosphor_exports'] = exports

    if disrupts_session_unit(word, args):
        return MSG_SESSION_UNIT
    if word in IPC_TOOLS and connects_ipc(args) and not isolated_ipc(cmd, scope, IPC_TOOLS[word]):
        return MSG_HOST_IPC
    return None
