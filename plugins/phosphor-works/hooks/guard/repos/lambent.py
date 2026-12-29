# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""Lambent (CLAUDE.md, workspace/tools/nested-phosphor).

The user may run Lambent and Phosphor as their live desktop session. The host-session rules block commands that
restart or stop the user's Phosphor or Lambent systemd units. They also block lambentctl and phosphorctl commands
that target the live IPC sockets.
"""

from repos import phosphor

CONFIG = {
    'messages': {
        'pkill': (
            'pkill and killall match by name, and the user may run Lambent and Phosphor on this desktop. '
            "`pkill lambent` or `pkill phosphor` stops the user's live shell or compositor, and the pattern can match "
            'the shell itself. List processes with `pgrep -a NAME`. Then run `kill PID` on a nested-session process.'
        ),
        'pgrep_kill': (
            "kill with PIDs from pgrep or pidof can match the user's live lambent or phosphor session. "
            'pgrep -f also matches the shell that runs the command because its command line holds the pattern. '
            'List the processes with `pgrep -a NAME`. Then run `kill PID` with the numbers in a separate command.'
        ),
        'install': (
            'Never install or uninstall the build (cmake --install, the install or uninstall target, '
            'cmake_install.cmake). The user installs Lambent. Only an install into a temporary directory '
            '(--prefix /tmp/... or DESTDIR=/tmp/... on the command itself) is allowed.'
        ),
    },
}


def check(cmd, guard, scope):
    return phosphor.check(cmd, guard, scope)
