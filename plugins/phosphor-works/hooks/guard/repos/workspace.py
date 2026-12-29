# SPDX-FileCopyrightText: 2026 Phosphor Works Team
# SPDX-License-Identifier: GPL-3.0-or-later
"""The workspace repository.

A session here may touch every app, so it combines the host rules of PlasmaZones, Afterglow, Phosphor, and Lambent.
It enables no sibling-repo protection because the sibling repositories are its working area.
"""

from repos import afterglow, plasmazones

CONFIG = {
    'messages': {
        'pkill': (
            'pkill and killall match by name, and the user runs suite apps on this desktop. '
            'Stopping plasmazonesd, KWin, Phosphor, Lambent, or Afterglow disrupts the real session or closes '
            'terminals, and the pattern can match the shell itself. List processes with `pgrep -a NAME`. Then run '
            '`kill PID` on a build-tree or nested-session process.'
        ),
        'pgrep_kill': (
            "kill with PIDs from pgrep or pidof can match the user's live desktop or terminal processes. "
            'pgrep -f also matches the shell that runs the command because its command line holds the pattern. '
            'List the processes with `pgrep -a NAME`. Then run `kill PID` with the numbers in a separate command.'
        ),
        'install': (
            'Never install or uninstall the build (cmake --install, the install or uninstall target, '
            'cmake_install.cmake, make post-install). The user installs the '
            'apps. Only an install into a temporary directory (--prefix /tmp/... or DESTDIR=/tmp/... on the command '
            'itself) is allowed.'
        ),
    },
    'command_tools': afterglow.CONFIG['command_tools'],
}


def check(cmd, guard, scope):
    return (plasmazones.check(cmd, guard, scope)
            or afterglow.check(cmd, guard, scope))
